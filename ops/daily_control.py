"""Explicit owner operations. No capability to send or change external accounts."""
import argparse, json, os, time, re
from datetime import datetime
from initiative.daily import Store, identity
from initiative.secret_text import halves, secret, told
from ops.daily_intent import ZONE, safe


def clean(text):
    if not text.strip() or len(text)>500 or not safe(text) or secret(text) or re.search(r'[<>\[\]{}\n`]|::|MEDIA:',text,re.I):
        raise ValueError('unsafe input')
    return text.strip()


def instant(value):
    if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d',value):
        raise ValueError('expected local YYYY-MM-DDTHH:MM')
    ts=datetime.fromisoformat(value).replace(tzinfo=ZONE).timestamp()
    if ts<=time.time():
        raise ValueError('deadline has passed')
    return ts


def command(store, argv):
    op,*args=argv
    if op in ('list','all'):
        return dict(rows=store.items() if op=='all' else store.list_open())
    if op=='history':
        with store.db() as db:
            return dict(rows=[json.loads(x[0]) for x in db.execute('SELECT data FROM journal WHERE id=? ORDER BY version',(args[0],))])
    event=dict(ref='manual:'+identity(json.dumps(argv,ensure_ascii=False)))
    if op=='add':
        p=argparse.ArgumentParser(allow_abbrev=False)
        p.add_argument('kind',choices='goal decision card commitment promise reminder brief review checkin'.split())
        p.add_argument('text')
        p.add_argument('--parent')
        p.add_argument('--actor',choices=('owner','assistant','third'),default='owner')
        p.add_argument('--due',type=instant)
        p.add_argument('--repeat',choices=('daily','weekly'))
        p.add_argument('--why',type=clean)
        p.add_argument('--origin')
        a=p.parse_args(args)
        if a.parent and not any(x['id']==a.parent for x in store.list_open()):
            raise ValueError('unknown parent')
        if not a.due and (a.kind in ('reminder','brief','review','checkin') or a.repeat):
            raise ValueError('deadline required')
        if a.origin:
            event['ref']=clean(a.origin)
        if halves([a.text,a.why]):
            raise ValueError('unsafe input')
        event.update(kind=a.kind,text=clean(a.text),actor=a.actor,due=a.due,parent=a.parent,why=a.why,
                     repeat={None:None,'daily':86400,'weekly':604800}[a.repeat],created=time.time())
    else:
        key,*rest=args
        row=next((x for x in store.items() if x['id']==key),None)
        if row is None:
            raise ValueError('unknown id')
        if row.get('delivery_owner'):
            raise ValueError('managed by '+row['delivery_owner'])
        event.update(target=key,expected=row['version'])
        event['ref']+=':'+str(row['version'])
        if op in ('close','cancel'):
            event.update(state='closed' if op=='close' else 'cancelled',due=None)
        elif op=='snooze' and row['state'] in ('open','waiting','clarify'):
            event.update(state='open',due=instant(rest[0]))
        elif op=='answer' and row['kind'] in ('card','decision','checkin','review'):
            event.update(state='closed',answer=clean(rest[0]),due=None)
            if told({**row,**event}):
                raise ValueError('unsafe input')
        elif op=='feedback' and rest[0] in ('useful','late','duplicate','irrelevant'):
            event.update(feedback=rest[0])
        else:
            raise ValueError('unsupported operation')
    key=store.ingest(event)
    return next(x for x in store.items() if x['id']==key)


def main(root,argv,*,current=lambda:True):
    from initiative.timebase import worker_lock
    os.umask(0o077)
    with worker_lock(root,0,current) as valid:
        if not valid():
            raise PermissionError('paused')
        store=Store(root,'uid:'+str(os.getuid()))
        if argv[:1]==['legacy']:
            from ops.daily_legacy import operate
            result=operate(store,root,argv[1:],time.time())
        else:result=command(store,argv)
        print(json.dumps(result,ensure_ascii=False))
