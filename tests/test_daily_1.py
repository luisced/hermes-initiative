import unittest, tempfile
from pathlib import Path
from importlib.util import find_spec
class Daily1(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec('initiative.daily'),'initiative.daily not implemented')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
    def test_reopen(self):
        from initiative.daily import Store
        def reopen(): return Store(self.root,'me')
        for ref in ('A','B','A'):
            reopen().ingest(dict(ref=ref,text='misma tarea',kind='promise',actor='me',due=None))
        self.assertEqual(len(reopen().list_open()),2)
        with self.assertRaises(PermissionError): Store(self.root,'other')
        self.assertEqual((self.root/'daily.sqlite').stat().st_mode & 511,384)
