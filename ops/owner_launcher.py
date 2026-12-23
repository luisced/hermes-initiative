"""Private, script-only Initiative. Install a copy pinned to a verified runtime tree."""
from pathlib import Path
import hashlib
import json
import os
import stat
import subprocess
import sys

PIN = 'BUILD_DIGEST'


def checked(path, directory=False):
    info = path.lstat()
    valid = (stat.S_ISDIR(info.st_mode) and info.st_mode & 0o777 == 0o700 if directory else
             stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_mode & 0o777 == 0o600)
    if not valid or info.st_uid != os.getuid() or path.resolve(strict=True) != path:
        raise PermissionError('private paths required')
    return path


def fingerprint(release):
    checked(release,True)
    if {p.name for p in release.iterdir()} != {'initiative','ops'}:
        raise PermissionError('unexpected directory')
    hashes = {}
    for name in ('initiative','ops'):
        for path in checked(release/name,True).iterdir():
            hashes[name+'/'+path.name] = hashlib.sha256(checked(path).read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()


def run():
    os.umask(0o077)
    script = checked(Path(__file__).absolute())
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        with open(os.devnull,'rb') as null:
            child = subprocess.run([sys.executable,'-IB',str(script),*sys.argv[1:]],stdin=null,
                                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=115)
        raise SystemExit(child.returncode)
    home = script.parent.parent
    if (checked(script.parent,True) != home/'scripts' or script.name != 'initiative_private.py'
            or home != Path(os.environ.get('HERMES_HOME',str(Path.home()/'.hermes')))):
        raise PermissionError('unexpected home')
    root = checked(home/'plugin-data/initiative-conversations',True)
    release = root/'BUILD_RELEASE'
    original = script.read_bytes()
    if PIN.encode() not in original or fingerprint(release) != PIN:
        raise PermissionError('build mismatch')
    checked(root/'settings.json')  # without it the hours would be read in another zone
    started = (root/'enabled').read_bytes()
    def enabled():
        try:
            return (not os.path.lexists(root/'stop') and checked(script).read_bytes() == original
                    and (root/'enabled').read_bytes() == started and fingerprint(release) == PIN)
        except OSError:
            return False
    sys.path.insert(0,str(release))
    from contextlib import ExitStack
    from ops import owner_runtime, owner_routes, private_tick, review_lane
    for name,module in tuple(sys.modules.items()):
        if name.startswith(('ops.','initiative.')) or name=='initiative':
            if not Path(module.__file__).resolve().is_relative_to(release):
                raise PermissionError('foreign module')
    owner = 'uid:'+str(os.getuid())
    grants=root/'owner-routes.json'
    bindings=owner_routes.read_bindings(grants,owner)
    def current():
        try:return enabled() and owner_routes.read_bindings(grants,owner)==bindings
        except (OSError,ValueError,TypeError):return False
    if len(sys.argv)>1 and sys.argv[1:] != [str(script)]:
        if sys.argv[1:] in (['pulse'],['brief']):
            import time
            from initiative.timebase import worker_lock
            began=time.monotonic()
            from persistence_assembly import profile_scope
            from ops.daily_pulse import run as engine
            from ops.daily_legacy import Legacy
            from ops.daily_health import problems
            from ops.daily_radar import prepare
            from ops.daily_radar_readers import Readers, calendars
            from ops.desktop_pilot import client_for_pilot, generate, post
            from ops import drafts, evidence
            from contextlib import closing
            from functools import cache, partial
            profile=profile_scope()
            if profile.name!='default' or profile.profile_dir!=home:
                raise PermissionError('scope')
            def left():return 100-(time.monotonic()-began)
            def authorized():return left()>0 and current()
            with worker_lock(root,60,authorized) as valid:
                def file_result(sid,body,guard):return post(profile,sid,owner,body,guard)
                def ask(guide,doc,guard):
                    with closing(client_for_pilot()) as client:return generate(client,doc,guard,guide=guide)
                started_at=time.time()
                @cache
                def chats():return private_tick.collect(home/'state.db',owner,started_at,bindings=bindings,clients=owner_runtime.CLIENTS)
                def prove(store,rows,now,live):
                    return evidence.look(store,rows,now,Readers(home=home),chats,partial(ask,evidence.GUIDE),live,left)
                def draft(store,row,file,now,live):
                    return drafts.write(store,row,file,now,chats,partial(ask,drafts.GUIDE),live,left)
                mode=sys.argv[1]
                status=engine(root,owner,mode,started_at,file_result,valid,clock=time.time,legacy=Legacy(home,root),left=left,prove=prove,draft=draft,
                              health=lambda now,budget:problems(home,root,now,budget),
                              radar=lambda store,now,live,budget:prepare(store,now,live,Readers(accounts=calendars(root),home=home),budget))
                with (root/'engine-events').open('a') as log:print(int(time.time()),mode,status,file=log)
                return
        if sys.argv[1]!='control' or not current():
            raise PermissionError('invalid operation')
        from ops.daily_control import main
        return main(root,sys.argv[2:],current=current)
    with ExitStack() as stack:
        service=review_lane.Service(stack,root)
        private_tick.main(root,home,owner,clients=owner_runtime.CLIENTS,bindings=bindings,
                          integration=owner_runtime.LocalOwner(owner,current,review=service))


if __name__ == '__main__':
    run()
