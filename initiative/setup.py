"""``hermes initiative``: install, upgrade, pause and remove the scheduled routines.

Enabling the plugin only adds tools to the owner's private chat. The routines exist after ``setup``: a private
copy of the runtime, three launchers that refuse to run any other copy, and three jobs in Hermes cron.
Running ``setup`` again upgrades them and keeps the journal, the pause and the jobs.
"""
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
from zoneinfo import ZoneInfo

from . import settings
from .daily import Store
from .timebase import worker_lock
from . import mailbox

SOURCE = Path(__file__).resolve().parents[1]
MAIN = 'initiative_private.py'
# Setup, the panel and the tools live in the plugin; the routines never need them.
RUNTIME = dict(
    initiative='__init__ daily desktop files follow mailbox secret_text settings timebase',
    ops='__init__ adaptive_memory coordination daily_control daily_health daily_intent daily_legacy daily_pulse daily_radar '
        'daily_radar_readers daily_worker desktop_context desktop_pilot drafts evidence owner_routes owner_runtime private_tick review_lane')
JOBS = dict(
    conversations=(MAIN, 'every 15m', 'Initiative · Conversations', False),
    pulse=('initiative_pulse.py', 'every 5m', 'Initiative · Pulse', True),
    brief=('initiative_brief.py', '0 8 * * *', 'Initiative · Brief', True))
WRAPPER = '''"""Initiative launcher: {mode}."""
import os,sys,hashlib
from pathlib import Path
p=Path(__file__).absolute().with_name('initiative_private.py')
if hashlib.sha256(p.read_bytes()).hexdigest()!={pin!r}:raise PermissionError('release drift')
os.execv(sys.executable,[sys.executable,'-IB',str(p),'{mode}'])
'''


def launcher(source=SOURCE):
    # Loaded by path: inside Hermes this package has another name, and the launcher is not part of it.
    spec = importlib.util.spec_from_file_location('initiative_owner_launcher', source/'ops/owner_launcher.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write(path, blob):
    """Replace a private file whole."""
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(blob)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def private(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if folder.is_symlink() or info.st_uid != os.getuid():
        raise PermissionError(f'{folder} must be your own folder')
    if info.st_mode & 0o777 != 0o700:
        folder.chmod(0o700)


HEADS = {MAIN: '"""Private, script-only Initiative.'} | {f'initiative_{m}.py': f'"""Initiative launcher: {m}."""' for m in ('pulse', 'brief')}


def ours(path):
    """Whether this launcher may be replaced or removed: only what setup wrote, told by its first line."""
    if not os.path.lexists(path):
        return True
    return path.is_file() and not path.is_symlink() and path.read_bytes().startswith(HEADS[path.name].encode())


def our_jobs(cron, saved=()):
    """Our jobs by launcher. A job is ours by its saved id, or by launcher and title after an interrupted setup."""
    titles = {script: title for script, _, title, _ in JOBS.values()}
    found = {}
    for job in cron.list_jobs(include_disabled=True):
        script = Path(str(job.get('script') or '')).name
        if script in titles and (job['id'] in saved or job.get('name') == titles[script]):
            found.setdefault(script, []).append(job)
    return found


def scripts_for(source, release, digest):
    """The three launchers, tied to this very copy."""
    text = (source/'ops/owner_launcher.py').read_text()
    if text.count('BUILD_DIGEST') != 1 or text.count('BUILD_RELEASE') != 1:
        raise ValueError('launcher template')
    main = text.replace('BUILD_DIGEST', digest).replace('BUILD_RELEASE', release.name).encode()
    pin = hashlib.sha256(main).hexdigest()
    return {MAIN: main} | {f'initiative_{mode}.py': WRAPPER.format(pin=pin, mode=mode).encode() for mode in ('pulse', 'brief')}


def current_code(root, source=SOURCE):
    """Whether the routines run the same code as the plugin, launchers included."""
    try:
        release, = root.glob('release-*')
        same = all((release/folder/(name+'.py')).read_bytes() == (source/folder/(name+'.py')).read_bytes()
                   for folder, names in RUNTIME.items() for name in names.split())
        blobs = scripts_for(source, release, launcher(source).fingerprint(release))
        return same and all((root.parents[1]/'scripts'/name).read_bytes() == blob for name, blob in blobs.items())
    except (OSError, ValueError):
        return False


def stage(source, root):
    """Copy the runtime under a name taken from its bytes. The same bytes are never copied twice."""
    module = launcher(source)
    work = Path(tempfile.mkdtemp(prefix='staging-', dir=root))
    try:
        for folder, names in RUNTIME.items():
            (work/folder).mkdir(mode=0o700)
            for name in names.split():
                write(work/folder/(name+'.py'), (source/folder/(name+'.py')).read_bytes())
        digest = module.fingerprint(work)
        release = root/('release-'+digest[:16])
        if not release.exists():
            work.rename(release)
        elif module.fingerprint(release) != digest:
            raise ValueError(f'{release} was changed; remove it and run setup again')
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return release, scripts_for(source, release, digest)


def install(home, choices, cron, source=SOURCE, now=time.time):
    """Install or upgrade. ``choices`` replaces only the settings it names. Returns the settings in use."""
    home = Path(home)
    if home.resolve() != home:
        raise PermissionError('the Hermes home must be a real path, without links')
    root, scripts = home.joinpath(*settings.ROOT), home/'scripts'
    values = settings.checked(settings.load(home) | choices)
    if values['vault'] and not Path(values['vault']).is_dir():
        raise ValueError('the vault folder does not exist')
    foreign = [name for name, *_ in JOBS.values() if not ours(scripts/name)]
    if foreign:
        raise ValueError('scripts of another program are in the way: '+', '.join(foreign))
    private(root)
    private(scripts)
    fresh = not os.path.lexists(root/'enabled')
    for name, content in (('lock', ''), ('enabled', str(now())), ('daily-start', str(now()))):
        if not os.path.lexists(root/name):
            write(root/name, content.encode())
    made = []
    try:
        with worker_lock(root, 120, lambda: True, allow_stopped=True):
            Store(root, 'uid:'+str(os.getuid()))
            release, blobs = stage(source, root)
            write(root/'settings.json', encoded(values))
            for name, blob in blobs.items():
                write(scripts/name, blob)
            known, jobs = our_jobs(cron, values['jobs'].values()), dict(values['jobs'])
            for name, (script, schedule, title, catch_up) in JOBS.items():
                job = known.get(script, [None])[0]
                if job is None:
                    job = cron.create_job(
                        'Run the local Initiative script. Its result goes to the private Inbox.', schedule, name=title, script=script,
                        no_agent=True, deliver='local', failure_deliver='local', timezone=values['timezone'], catch_up=catch_up)
                    made.append(job['id'])
                if job.get('timezone') != values['timezone']:
                    cron.update_job(job['id'], dict(timezone=values['timezone']))
                jobs[name] = job['id']
            values = dict(values, jobs=jobs)
            write(root/'settings.json', encoded(values))
            for old in root.glob('release-*'):
                if old != release:
                    shutil.rmtree(old)
    except BaseException:
        if fresh:
            # Half installed, the tools would accept reminders that nothing delivers.
            for name in ('enabled', 'daily-start'):
                (root/name).unlink(missing_ok=True)
            for key in made:
                cron.remove_job(key)
        raise
    return values


def encoded(values):
    return json.dumps(values, ensure_ascii=False, indent=2, sort_keys=True).encode()


def remove(home, cron):
    """Take the routines away. The journal stays: it is the owner's."""
    home = Path(home)
    root, scripts = home.joinpath(*settings.ROOT), home/'scripts'
    try:
        saved = settings.load(home)
    except (OSError, ValueError):
        saved = None  # a broken file must not keep the routines alive

    def clear():
        found = [j for jobs in our_jobs(cron, saved['jobs'].values() if saved else ()).values() for j in jobs]
        if not saved:  # no ids to go by: whatever runs a launcher of ours
            found += [j for j in cron.list_jobs(include_disabled=True) if j not in found and (n := Path(str(j.get('script') or '')).name) in HEADS
                      and os.path.lexists(scripts/n) and ours(scripts/n)]
        for job in found:
            cron.remove_job(job['id'])
        # Without these marks the tools accept nothing, and a later setup does not read old chat again.
        for name in ('enabled', 'daily-start'):
            (root/name).unlink(missing_ok=True)
        for name in HEADS:
            if os.path.lexists(scripts/name) and ours(scripts/name):
                (scripts/name).unlink()
        if saved and (root/'settings.json').exists():
            write(root/'settings.json', encoded(dict(saved, jobs={})))
        for release in root.glob('release-*'):
            shutil.rmtree(release)
    if all(os.path.lexists(root/name) for name in ('lock', 'enabled', 'daily-start')):
        with worker_lock(root, 120, lambda: True, allow_stopped=True):  # a delivery on its way ends first
            clear()
    else:
        clear()
    return root


def resume(root, now=time.time):
    """Deliver again. A pause asked in chat before this moment no longer counts."""
    with worker_lock(root, 120, lambda: True, allow_stopped=True):
        write(root/'enabled', str(now()).encode())
        (root/'stop').unlink(missing_ok=True)


def report(home, cron):
    home = Path(home)
    root = home.joinpath(*settings.ROOT)
    if not (root/'settings.json').exists():
        return ['Initiative is not set up. Run: hermes initiative setup']
    values = settings.load(home)
    if not os.path.lexists(root/'enabled'):
        return ['The routines are not installed; your journal is kept. Run: hermes initiative setup']
    jobs = {j['id']: j for j in cron.list_jobs(include_disabled=True)}
    lines = ['Paused. Run: hermes initiative resume' if os.path.lexists(root/'stop') else 'Active.',
             f"Time zone: {values['timezone']}", f"Model: {values['model'] or 'none; no chat text is sent to a model'}",
             f"Follow-ups: {'on' if values['followups'] else 'off'}",
             f"Evidence: {', '.join(values['evidence']) or 'none'}", f"Drafts: {'on' if values['drafts'] else 'off'}"]
    if not current_code(root):
        lines.append('The routines run older code than the plugin. Run: hermes initiative setup')
    for name, (_, schedule, _, _) in JOBS.items():
        job = jobs.get(values['jobs'].get(name))
        if not job:
            lines.append(f'{name}: missing. Run: hermes initiative setup')
            continue
        last = job.get('last_run_at')
        last = datetime.fromisoformat(last).astimezone(ZoneInfo(values['timezone'])).strftime('%Y-%m-%d %H:%M') if last else 'never'
        lines.append(f"{name}: {'on' if job.get('enabled', True) else 'off'}, {schedule}, last run {last} {job.get('last_status') or ''}".rstrip())
    if (root/'daily.sqlite').exists():
        try:
            lines.append(f"Open items: {len(Store(root, 'uid:'+str(os.getuid())).list_open())}")
        except sqlite3.Error as error:
            lines.append(f'Journal: cannot be read ({type(error).__name__})')
    return lines


def zone():
    """The IANA name of this computer's time zone, or None."""
    link = os.path.realpath('/etc/localtime')
    for name in (os.environ.get('TZ', '').lstrip(':'), link.partition('/zoneinfo/')[2]):
        try:
            if name and ZoneInfo(name):
                return name
        except (OSError, ValueError, KeyError):
            continue
    return None


def arguments(parser):
    actions = parser.add_subparsers(dest='action', required=True)
    p = actions.add_parser('setup', help='install the routines, or upgrade them')
    p.add_argument('--timezone', help="IANA name, e.g. Europe/Madrid; this computer's by default")
    p.add_argument('--assistant', help='the name you call the assistant by; "hermes" by default')
    p.add_argument('--vault', help='folder of Markdown notes the Brief may read; "none" disconnects it')
    p.add_argument('--meetings', action='append', help='folder of meeting notes inside the vault; repeat for more, "none" for no folder')
    p.add_argument('--followups', choices=('on', 'off'), help='ask whether reminders and promises are done; on by default')
    p.add_argument('--model', help='let the routines send recent private chat text to this model; "none" turns it off')
    p.add_argument('--provider', help='the Hermes provider of that model; "openai-codex" by default')
    p.add_argument('--evidence', action='append', choices=(*settings.EVIDENCE, 'none'),
                   help='look here, before asking, whether something is already done; repeat for more. It sends what it finds to the model')
    p.add_argument('--drafts', choices=('on', 'off'), help='write a first version of what a pending matter needs; it is never sent. Off by default')
    actions.add_parser('check-mail', help='try the mail settings; shows only how many messages it can see')
    actions.add_parser('status', help='what is installed and when it last ran')
    actions.add_parser('pause', help='stop delivering; nothing is lost')
    actions.add_parser('resume', help='deliver again')
    actions.add_parser('uninstall', help='remove routines and launchers; keeps your journal')


def main(home, args, cron, say=print):
    os.umask(0o077)
    root = Path(home).joinpath(*settings.ROOT)
    if args.action == 'setup':
        picked = {k: getattr(args, k) for k in ('timezone', 'assistant', 'meetings') if getattr(args, k)}
        if picked.get('meetings') == ['none']:
            picked['meetings'] = []
        if args.evidence:
            picked['evidence'] = [] if 'none' in args.evidence else list(dict.fromkeys(args.evidence))
            if 'mail' in picked['evidence']:
                mailbox.config(root)
        if args.provider:
            picked['provider'] = args.provider
        if args.drafts:
            picked['drafts'] = args.drafts == 'on'
        if args.followups:
            picked['followups'] = args.followups == 'on'
        if args.vault:
            picked['vault'] = None if args.vault == 'none' else str(Path(args.vault).expanduser().resolve())
        if args.model:
            picked['model'] = None if args.model == 'none' else args.model
            if args.model == 'none':
                picked.update(evidence=[], drafts=False)  # both go to the model, so they end with it
        if 'timezone' not in picked and not (root/'settings.json').exists():
            picked['timezone'] = zone()
            if not picked['timezone']:
                raise SystemExit('Tell your time zone: hermes initiative setup --timezone Europe/Madrid')
        install(home, picked, cron)
        say('Installed. Restart the Hermes gateway so the tools use the same settings.')
    elif args.action == 'check-mail':
        cfg = mailbox.config(root)
        try:
            for folder in ('sent', 'inbox'):
                say(f"{cfg[folder]}: {len(mailbox.headers(cfg, folder, time.time()-7*86400, 20))} messages in the last week")
        except Exception as error:  # imaplib raises its own kinds, and their text may hold what the server said
            raise SystemExit(f'Mail cannot be read ({type(error).__name__})')
        return
    elif args.action in ('pause', 'resume'):
        if not os.path.lexists(root/'enabled'):
            raise SystemExit('Initiative is not set up.')
        if args.action == 'pause':
            (root/'stop').touch(0o600)
        else:
            resume(root)
    elif args.action == 'uninstall':
        say(f'Removed. Your journal stays in {remove(home, cron)}')
        return
    for line in report(home, cron):
        say(line)


def register(ctx):
    if ctx.profile_name != 'default':
        return

    def run(args):
        from cron import jobs
        from hermes_constants import get_hermes_home
        try:
            main(get_hermes_home(), args, jobs)
        except (OSError, ValueError) as error:
            raise SystemExit(f'Initiative: {error}')
    ctx.register_cli_command('initiative', 'Goals, promises and reminders to your private Inbox', arguments, run)
