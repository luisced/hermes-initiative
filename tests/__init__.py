"""Every test runs with these settings and a home of its own, never with the profile of whoever runs them."""
import atexit
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import tempfile
import unittest

# On macOS the temporary folder is behind a link, /var, and the journal refuses links on purpose.
tempfile.tempdir = os.environ['TMPDIR'] = os.path.realpath(tempfile.gettempdir())
HOME = tempfile.mkdtemp(prefix='initiative-tests.')
atexit.register(shutil.rmtree, HOME, True)
os.environ['HERMES_HOME'] = str(Path(HOME).resolve()/'.hermes')

from initiative import settings  # noqa: E402

settings.values.update(settings.checked(dict(
    timezone='America/Mexico_City', assistant='Hermes', model='test-model', common_words=['Carlos', 'Umbrella'],
    meetings=['Work/Meetings', 'Personal/Meetings', 'Inbox/Meetings'], mail_queue='plugin-data/mail/continuous.sqlite',
    jobs=dict(conversations='aaaaaaaaaaa1', pulse='aaaaaaaaaaa2', brief='aaaaaaaaaaa3', mail='aaaaaaaaaaa4', hyperactive='aaaaaaaaaaa5'))))

# These read or write through Hermes itself. Without it installed they are skipped, never passed.
needs_hermes = unittest.skipUnless(find_spec('gateway') and find_spec('requests'), 'needs the Hermes runtime')
