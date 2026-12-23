"""The owner's choices, read once from a private file that ``hermes initiative setup`` writes."""
import json
import os
from pathlib import Path
import re
import stat
import unicodedata
from zoneinfo import ZoneInfo

ROOT = ('plugin-data', 'initiative-conversations')
EVIDENCE = ('mail', 'chats', 'notes')
DEFAULTS = dict(
    timezone='UTC',
    assistant='hermes',     # the name the owner calls the assistant by; it is not part of a request
    model=None,             # None: no text of any chat is sent to a model by the routines
    provider='openai-codex',  # the Hermes provider that serves the model
    evidence=[],            # where to look, before asking, whether something is already done; needs a model
    drafts=False,           # write a first version of what a pending matter needs; needs a model
    vault=None,             # folder of Markdown notes the Brief may read
    meetings=[],            # folders of meeting notes, relative to the vault
    common_words=[],        # names in too many titles to tell a goal apart
    followups=True,         # ask whether reminders and promises are done
    jobs={},                # routine -> id in Hermes cron
    mail_queue=None)        # optional queue of another plugin, relative to the Hermes home
SHAPES = dict(timezone=str, assistant=str, model=(str, type(None)), vault=(str, type(None)), meetings=list,
              common_words=list, followups=bool, provider=str, evidence=list, drafts=bool, jobs=dict, mail_queue=(str, type(None)))


def hermes_home():
    return Path(os.environ.get('HERMES_HOME') or Path.home()/'.hermes')


def checked(values):
    """Defaults plus these values. A wrong one is an error: a guessed time zone would move every reminder."""
    if not isinstance(values, dict) or set(values)-set(DEFAULTS):
        raise ValueError('unknown Initiative setting')
    values = DEFAULTS | values
    for name, shape in SHAPES.items():
        if not isinstance(values[name], shape):
            raise ValueError('invalid Initiative setting: '+name)
    texts = [*values['meetings'], *values['common_words'], *values['jobs'], *values['jobs'].values()]
    if not all(isinstance(x, str) and x for x in texts) or not spoken(values['assistant']):
        raise ValueError('invalid Initiative setting')
    if not set(values['evidence']) <= set(EVIDENCE) or not re.fullmatch(r'[\w.:-]{1,80}', values['provider']) or values['provider'] == 'auto':
        raise ValueError('invalid Initiative setting: evidence or provider')
    if values['evidence'] and not values['model']:
        raise ValueError('evidence needs a model')
    if values['drafts'] and not values['model']:
        raise ValueError('drafts need a model')
    if 'notes' in values['evidence'] and not (values['vault'] and values['meetings']):
        raise ValueError('evidence in notes needs a vault and its folders of meetings')
    try:
        ZoneInfo(values['timezone'])
    except (OSError, ValueError, KeyError):  # not found is a KeyError
        raise ValueError('unknown time zone: '+values['timezone']) from None
    return values


def load(home=None):
    path = Path(home or hermes_home()).joinpath(*ROOT, 'settings.json')
    try:
        info = path.lstat()
    except FileNotFoundError:
        return checked({})
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise PermissionError(f'{path} must be your own file, with permission 0600')
    try:
        return checked(json.loads(path.read_text()))
    except ValueError as error:
        raise ValueError(f'{path}: {error}. Fix it, or delete it and run setup again with your options') from None


def spoken(name):
    """The assistant's name as the folded text of a message has it, ready for a pattern."""
    folded = unicodedata.normalize('NFKD', name.casefold())
    return ' '.join(re.findall(r'[^\W_]+', ''.join(c for c in folded if not unicodedata.combining(c))))


def current(home):
    """Whether this process reads hours and names as the installed routines do. Changing them needs a restart."""
    mine = globals().get('values') or __getattr__('values')
    try:
        return (Path(home).joinpath(*ROOT, 'settings.json').exists()
                and all(load(home)[k] == mine[k] for k in ('timezone', 'assistant')))
    except (OSError, ValueError):
        return False


def __getattr__(name):
    # Read on first use, not on import: with a broken file the setup command must still load.
    if name not in ('values', 'NAME'):
        raise AttributeError(name)
    chosen = load()
    globals().update(values=chosen, NAME=re.escape(spoken(chosen['assistant'])))
    return globals()[name]
