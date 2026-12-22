"""An interval is no hour: he is asked."""
from datetime import datetime
import unittest

from ops.daily_intent import ZONE, deadline

MONDAY = datetime(2026, 12, 21, 10, tzinfo=ZONE).timestamp()


class When(unittest.TestCase):
    def test_an_interval_is_asked(self):
        for text in ('mañana ir a la junta de 8 am a 9:30 am', 'mañana ir a la junta de 17:00 a 18:30', 'mañana ir a la junta de cinco a 6:30'):
            self.assertIsNone(deadline('Recuérdame '+text, MONDAY), text)


if __name__ == '__main__':
    unittest.main()
