"""Runtime attachment to the no-agent worker. No operator, accounts or real stores."""
import importlib.util
import json
import unittest

from ops import desktop_context as ctx, private_tick as tick
from tests import test_desktop_context


class OwnerRuntime(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('ops.owner_runtime'), 'no runtime for no-agent cron')
        from ops import owner_runtime
        self.rt = owner_runtime
        self.f = test_desktop_context.Conversations()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.live = True
        self.flow = owner_runtime.LocalOwner('owner',lambda:self.live)
        self.out = []

    def cycle(self,draft):
        def post(key,text,current):
            self.assertTrue(current())
            self.out.append(text)
            return True
        return tick.tick(self.f.folder,self.f.path,'owner',800,lambda:1500,draft,post,
                         clients=self.rt.CLIENTS,integration=self.flow)

    def test_web_and_desktop_one_piece_reviewed_and_not_repeated(self):
        self.f.db.execute("UPDATE session_admissions SET payload_json=json_set(payload_json,'$.surface_v1.client.kind','webapp','$.surface_v1.client.name','hermes-webapp') WHERE target_session_id='here'")
        self.f.db.commit()
        def draft(doc,current):
            self.assertTrue(current())
            self.assertIn('ante un grupo de niños',doc)
            self.assertNotIn('Museo Solar',doc)
            return json.dumps(dict(basis=['n0','b0'],title='Una entrada jugando',gap='Apertura',body='Cierra los ojos. Escucha el viento entre los árboles. ¿Qué pájaro imaginarías entre las ramas?'))
        self.assertEqual(self.cycle(draft),'filed')
        self.assertEqual(self.cycle(self.fail),'daily-limit')
        self.assertEqual(len(self.out),1)

    def test_withdrawal_and_pending_closure_are_final(self):
        def revoke(doc,current):
            self.live = False
            self.assertFalse(current())
            return 'SILENCIO'
        self.assertEqual(self.cycle(revoke),'stale')
        self.assertEqual(self.cycle(self.fail),'idle')
        self.assertFalse(self.out)

    def test_local_preference_is_not_evidence_or_a_remote_query(self):
        row,packet = next(tick.options(tick.collect(self.f.path,'owner',1500),1500,self.f.folder))
        cycle = self.flow.bind('owner',row)
        self.assertIsNone(self.flow.bind('someone-else',row))
        hint = ctx._item('previous','user',901,'Para Museo Bruma prefiero dibujos en verde.','hint')
        self.assertIsNone(cycle.enrich(ctx.Packet(packet.new,(hint,)),lambda:True))
        enriched = cycle.enrich(ctx.Packet(packet.new,(hint,)+packet.history),lambda:True)
        notes = [e for e in enriched.history if e.source=='memory']
        self.assertEqual([e.text for e in notes],[hint.text])
        other = ctx._item('previous','user',902,'Para Museo Bruma prefiero dibujos en azul.','other')
        self.assertNotIn('prefiero', cycle.enrich(ctx.Packet(packet.new,(hint,other)+packet.history),lambda:True).prompt())

    def test_numeric_review_is_bound_to_one_piece_and_rechecks_scope(self):
        row,_ = next(tick.options(tick.collect(self.f.path,'owner',1500),1500,self.f.folder))
        cycle = self.flow.bind('owner',row)
        self.assertEqual(cycle.verify('x'*2600,lambda:True),'over-limit')
        self.assertNotEqual(cycle.verify('y'*100,lambda:True),'verified')
        cycle = self.flow.bind('owner',row)
        self.assertEqual(cycle.verify('y'*101,lambda:True),'verified')
        self.live = False
        self.assertFalse(cycle.current())

    def test_stop_and_earlier_closure_do_not_start_writer(self):
        self.f.text('live',1210,'Ya lo resolví, gracias.')
        self.assertEqual(self.cycle(self.fail),'idle')
        (self.f.folder/'stop').touch()
        self.assertEqual(self.cycle(self.fail),'paused')
        self.assertFalse(self.out)
