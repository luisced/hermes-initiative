"""Disposable transport tests; no host tasks, profiles, text or model calls."""
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch
import sqlite3, tempfile, unittest
from ops import owner_runtime as host, private_tick as tick
from tests import needs_hermes


class Lane(unittest.TestCase):
    def setUp(self):
        from ops import review_lane as lane
        self.lane=lane
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        self.live=True
        self.owner=host.LocalOwner('owner',lambda:self.live,review=lane.Service(self.stack,self.path))
        self.entry=tick.Entry('private',123,'NOT FORWARDABLE','a'*64,'',123)

    @needs_hermes
    def test_isolated_native_review_and_recheck(self):
        flow=self.owner.bind('owner',self.entry)
        with patch.object(self.lane,'specialist',wraps=self.lane.specialist) as worker:
            self.assertEqual(flow.verify('DO NOT SEND THIS',flow.current),'verified')
            self.assertEqual(worker.call_count,1)
            self.assertEqual(worker.call_args.args[:2],(16,2566))
            self.assertNotIn('SEND',str(worker.call_args))
        self.assertTrue(flow.current())
        path,=self.path.rglob('board.db')
        with closing(sqlite3.connect(path,isolation_level=None)) as db:
            body,status=db.execute('SELECT body,status FROM tasks').fetchone()
            self.assertEqual(status,'review');self.assertNotIn('DO NOT SEND',body)
            db.execute("UPDATE task_runs SET metadata='{}'")
        self.assertFalse(flow.current());self.assertFalse(flow.current())
        self.stack.close();self.assertFalse(path.exists())

    @needs_hermes
    def test_disagreement_and_revocation_are_terminal(self):
        flow=self.owner.bind('owner',self.entry)
        with patch.object(self.lane,'specialist',return_value=2):
            self.assertEqual(flow.verify('draft',flow.current),'contradicted')
        self.assertFalse(flow.current())
        self.assertNotEqual(flow.verify('retry',lambda:True),'verified')
        flow=self.owner.bind('owner',self.entry)
        def drop(*a):self.live=False;return 0
        with patch.object(self.lane,'specialist',side_effect=drop):
            self.assertNotEqual(flow.verify('text',flow.current),'verified')
        self.assertFalse(flow.current())

    def test_solver_contract(self):
        self.assertEqual(self.lane.specialist(2567,2566,self.path),1)
        self.assertEqual(self.lane.specialist(2566,2566,self.path),0)
        with self.assertRaises(ValueError):self.lane.specialist(True,2566,self.path)
