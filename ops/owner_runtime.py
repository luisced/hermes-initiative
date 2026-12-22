"""Private script adapter for a tool-free scheduler. No profiles, banks or task dispatch.

Unlike the interactive Session, this process may only reuse material the existing
owner selector has already admitted. No cron-to-primary promotion or fallback calls.
"""
import json
import re
import time

from ops import adaptive_memory as memory, coordination as co, desktop_context as ctx
from ops import private_tick as tick

CLIENTS = (('webapp','hermes-webapp'),)
_LIMIT = 64 + 2 + 2500  # native title, separator, body
_CHECK = 'local-length'
_SELF = re.compile(r'\b(prefiero|yo prefiero|i prefer)\b')


def _preferences(packet):
    """Demote simple first-person preferences; never make them a reason to act."""
    context = []
    notes = {}
    skip = any(memory.hold(x.text) for x in packet.new)
    terms = tick.subject(packet.new[-1].text)
    for item in packet.history:
        if item.source == 'memory':
            continue
        msg = memory.normalized(item.text)
        if item.actor != 'user':
            context.append(item)
            continue
        if (not _SELF.search(msg) or memory._ASK_STYLE.search(msg) or
                memory._CORRECTION.search(msg) or tick.CORRECTION.search(msg) or
                tick.CLOSED.search(msg) or ctx.stopped(item.text) or tick.SIGNAL.search(msg)):
            skip |= memory.hold(item.text)
            context.append(item)
            continue
        # Hold the preference itself if it includes another veto or a risky instruction.
        if (len(item.text) <= 300 and item.text.isprintable() and ctx.safe(item.text)
                and not memory._RISK.search(msg) and not memory._NO_MEMORY.search(_SELF.sub('',msg))
                and not any(c in item.text for c in '<>[]{}\\`') and terms & tick.subject(item.text)):
            notes[msg] = item
        else:
            skip = True
    if not context:
        return None
    base = ctx.Packet(packet.new,tuple(context))
    if not skip and len(notes) == 1:
        pref = next(iter(notes.values()))
        hint = ctx._item('memory','advisory',pref.at,pref.text,pref.revision)
        enriched = ctx.Packet(packet.new,base.history+(hint,))
        if len(enriched.prompt()) <= 9000:
            return enriched
    return base


def _local_check(body):
    # This is a pure, local constraint check, never a dispatcher or a model verdict.
    request = json.loads(body,object_pairs_hook=ctx.desktop._unique)
    facts = request['facts']
    if (request['operation'] != 'length' or request['tools'] != []
            or set(facts) != {'draft_chars','limit_chars'} or not all(co._uint(v) for v in facts.values())):
        raise ValueError('invalid local check')
    return max(0, facts['draft_chars']-facts['limit_chars'])


class LocalOwner:
    def __init__(self,owner,enabled,*,review=None):
        self.owner, self.enabled, self.review = owner,enabled,review

    def bind(self,owner,entry):
        if (not owner or owner != self.owner or entry.kind != 'turn' or not self.enabled()
                or not re.fullmatch('[0-9a-f]{64}',entry.key)):
            return None
        return _Cycle(self,entry)


class _Cycle:
    def __init__(self,host,entry):
        self.host = host
        now = int(time.time())
        self.text = None
        self.receipt = None
        self.verified = None
        self.rejected = False
        request = co.Request(host.owner,'private-inbox',entry.key,'length')
        # Short-lived, purely internal permission for numeric projection of this piece.
        self.grant = co.Grant(request,_CHECK,1,now,now+100)
        self.gate = co.Gate({'length':_CHECK},self._resolve,self._read,lambda:int(time.time()))

    def _resolve(self,request):
        if request == self.grant.request and self.host.enabled():
            return self.grant
        return None

    def _read(self,request,keys):
        if self.text is None or keys != ('draft_chars','limit_chars') or request != self.grant.request:
            return None
        return co.Facts(request,1,dict(draft_chars=len(self.text),limit_chars=_LIMIT))

    def current(self):
        if self.rejected or self.gate._current(self.grant.request) != self.grant:
            return False
        if self.receipt is None:
            return True
        if self.host.review is not None and (self.verified is None or not self.verified()):
            self.rejected = True
            return False
        fresh = self.gate.prepare(self.grant.request,expected=self.grant)
        return fresh == self.receipt and _local_check(fresh.body) == 0 and len(self.text) <= _LIMIT

    def enrich(self,packet,current):
        return _preferences(packet) if packet.new and current() else None

    def verify(self,text,current):
        if self.text is not None or type(text) is not str or not text or not current():
            return 'stale'
        self.text = text
        brief = self.gate.prepare(self.grant.request,expected=self.grant)
        if not brief or not current():
            return 'stale'
        if self.host.review is not None:
            status, proof = self.host.review.run(self.gate,brief,current)
            if status != 'verified' or not callable(proof):
                self.rejected=True
                return status if status!='verified' else 'no-review'
            self.verified=proof
        result = _local_check(brief.body)
        if not co._uint(result) or result != max(0,len(text)-_LIMIT):
            return 'contradicted'
        if result:
            return 'over-limit'
        self.receipt = brief
        return 'verified' if current() and self.current() else 'stale'
