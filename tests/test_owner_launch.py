"""Executable private scheduler contract; never use the operator's profile."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import os
import sys
import subprocess

from initiative import setup
from tests import needs_hermes


class Launch(unittest.TestCase):
    def setUp(self):
        self.repo = Path(__file__).resolve().parents[1]
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        profile = home / 'disposable'
        self.env = dict(HOME=str(home),HERMES_HOME=str(profile),TMPDIR=str(home),PATH=os.defpath,
                        HERMES_DISABLE_LAZY_INSTALLS='1',LC_ALL='C.UTF-8',TZ='UTC',
                        PYTHONNOUSERSITE='1',PYTHONPATH=os.environ.get('PYTHONPATH',''))
        self.root = profile/'plugin-data/initiative-conversations'
        self.root.mkdir(mode=0o700,parents=True)
        (self.root/'enabled').write_text('1')
        (self.root/'settings.json').write_text('{"timezone": "UTC"}')
        (self.root/'settings.json').chmod(0o600)
        self.script = profile/'scripts/initiative_private.py'
        self.script.parent.mkdir(mode=0o700)
        self.release, blobs = setup.stage(self.repo, self.root)
        for name, blob in blobs.items():
            setup.write(self.script.with_name(name), blob)
        self.profile = profile

    def run_script(self):
        # Import the host dependencies exactly as the test interpreter sees them;
        # nothing from the checkout may replace the copied worker.
        runner = "import sys,runpy; sys.path[0:0]="+repr([p for p in sys.path if p and not p.startswith(str(self.repo))])+";runpy.run_path(sys.argv[1],run_name='__main__')"
        return subprocess.run([sys.executable,'-IB','-c',runner,str(self.script)],cwd=self.profile,
                              env=self.env,stdin=subprocess.DEVNULL,capture_output=True,timeout=30)

    @needs_hermes
    def test_stop_is_preserved_and_no_other_file_is_opened_as_a_profile(self):
        (self.root/'stop').touch()
        result = self.run_script()
        self.assertEqual(result.returncode,0,result.stderr[-400:])
        self.assertEqual(result.stdout,b'')
        self.assertEqual((self.root/'events').read_text().split()[-1],'paused')
        self.assertFalse((self.profile/'state.db').exists())

    def test_modified_module_stops_before_worker(self):
        (self.root/'stop').touch()
        (self.release/'ops/owner_runtime.py').write_text('raise RuntimeError("bad")')
        result = self.run_script()
        self.assertNotEqual(result.returncode,0)
        self.assertIn(b'build mismatch',result.stderr)
        self.assertFalse((self.root/'events').exists())
