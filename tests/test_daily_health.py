import json, sqlite3, tempfile, time, unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from initiative.daily import Store
from ops import daily_health as health
from ops.daily_health import ROUTINES, problems
from ops.daily_intent import ZONE
from ops.daily_pulse import run

NOW = datetime(2026,12,21,14,0,tzinfo=ZONE)


class Health(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name);(self.home/'cron').mkdir()
        self.root=self.home/'plugin-data/initiative-conversations';self.root.mkdir(parents=True,mode=0o700)
        self.jobs={n:dict(id=r.job,enabled=True,created_at='2026-12-01T00:00:00-06:00') for n,r in ROUTINES.items()}
        self.save()
        with self.cron() as db:
            db.execute('CREATE TABLE executions(id INTEGER PRIMARY KEY,job_id,status,claimed_at,finished_at,scheduled_instant)')
        self.sent=[]
        for name,r in ROUTINES.items():
            if r.every:
                for n in range(12):self.ran(name,NOW-timedelta(seconds=n*r.every))
        self.ran('brief',NOW.replace(hour=8))

    def cron(self):return sqlite3.connect(self.home/'cron/executions.db')
    def save(self):(self.home/'cron/jobs.json').write_text(json.dumps(dict(jobs=list(self.jobs.values()))))
    def ran(self,name,at,status='completed'):
        with self.cron() as db:
            db.execute('INSERT INTO executions(job_id,status,claimed_at,finished_at) VALUES(?,?,?,?)',(ROUTINES[name].job,status,at.isoformat(),at.isoformat()))
    def forget(self,name,after=None):
        with self.cron() as db:
            db.execute('DELETE FROM executions WHERE job_id=? AND claimed_at>?',(ROUTINES[name].job,after.isoformat() if after else ''))
    def found(self,at=NOW):return [p.name for p in problems(self.home,self.root,at.timestamp())]
    def pulse(self,at=NOW,engine='pulse'):
        def post(sid,body,check):self.sent.append((sid,body));return True
        return run(self.root,'me',engine,at.timestamp(),post,lambda:True,health=lambda now,budget:problems(self.home,self.root,now,budget))

    def test_everything_works(self):
        self.assertEqual(self.found(),[])
        self.assertEqual(self.pulse(),'idle')

    def test_one_failure_is_not_a_problem(self):
        self.ran('conversations',NOW+timedelta(minutes=1),'failed')
        self.assertEqual(self.found(NOW+timedelta(minutes=2)),[])

    def test_a_stopped_routine_is_told_once(self):
        self.forget('conversations',NOW-timedelta(hours=1))
        for n in range(3):self.ran('conversations',NOW-timedelta(minutes=n*15),'failed')
        self.assertEqual(self.found(),['conversations'])
        self.assertEqual(self.pulse(),'filed')
        self.assertEqual(self.pulse(NOW+timedelta(minutes=5)),'idle')
        self.assertEqual(len(self.sent),1)
        self.assertIn('Conversaciones',self.sent[0][1])

    def test_one_long_incident_is_told_once_though_its_start_is_forgotten(self):
        # Hermes keeps the last 1000 runs of every job together: about a day.
        self.forget('conversations',NOW-timedelta(hours=1));self.pulse()
        self.forget('conversations')
        self.ran('conversations',NOW,'failed')
        self.assertEqual(self.pulse(NOW+timedelta(minutes=5)),'idle')
        del self.jobs['mail'];self.save();self.pulse(NOW+timedelta(minutes=6))
        self.forget('mail');self.pulse(NOW+timedelta(minutes=7))
        self.assertEqual([('Conversaciones' in b,'Mail' in b) for _,b in self.sent],[(True,False),(False,True)])

    def test_a_new_incident_is_told_again(self):
        self.forget('mail',NOW-timedelta(hours=1));self.pulse()
        self.ran('mail',NOW)
        later=NOW+timedelta(hours=2)
        for n in range(12):self.ran('pulse',later-timedelta(minutes=5*n))
        for n in range(12):self.ran('conversations',later-timedelta(minutes=15*n))
        for n in range(12):self.ran('hyperactive',later-timedelta(minutes=5*n))
        self.pulse(later)
        self.assertEqual(len(self.sent),2)

    def test_an_old_incident_never_silences_a_new_one(self):
        # Told and recovered long ago. The new failure lost its last good run before anyone could tell it.
        self.forget('mail',NOW-timedelta(hours=1));self.pulse()
        later=NOW+timedelta(days=60)
        with self.cron() as db:db.execute('DELETE FROM executions')
        for name in ('pulse','conversations','hyperactive'):
            for n in range(12):self.ran(name,later-timedelta(seconds=n*ROUTINES[name].every))
        self.ran('brief',later.replace(hour=8));self.ran('mail',later-timedelta(minutes=5),'failed')
        self.assertEqual([self.pulse(later+timedelta(minutes=5*n)) for n in range(3)],['filed','idle','idle'])
        # Still broken a day later, with every run of today forgotten: it is the same one.
        for day in (1,2):
            at=later+timedelta(days=day)
            with self.cron() as db:db.execute('DELETE FROM executions WHERE claimed_at<?',((at-timedelta(hours=25)).isoformat(),))
            for name in ('pulse','conversations','hyperactive'):
                for n in range(12):self.ran(name,at-timedelta(seconds=n*ROUTINES[name].every))
            self.ran('brief',at.replace(hour=8))
            self.assertEqual(self.pulse(at),'idle')
        self.assertEqual(['Mail' in b for _,b in self.sent],[True,True])

    def test_a_routine_never_reports_itself_while_it_runs(self):
        self.forget('pulse',NOW-timedelta(hours=2))
        self.assertEqual(self.found(),['pulse'])
        self.assertEqual(self.pulse(),'idle')

    def test_two_broken_records_are_noted_once_an_hour(self):
        for n in range(6):
            health.note(self.root,NOW.timestamp()+n*300,('_schedule','_mail_queue')[n%2],ValueError())
        self.assertEqual(len((self.root/'daily-errors').read_text().splitlines()),2)
        health.note(self.root,NOW.timestamp()+7200,'_schedule',ValueError())
        self.assertEqual(len((self.root/'daily-errors').read_text().splitlines()),3)

    def test_a_computer_that_was_off_is_not_a_failure(self):
        for name in ('conversations','mail','pulse','hyperactive'):self.forget(name,NOW-timedelta(hours=5))
        self.ran('pulse',NOW)
        self.assertEqual(self.found(),[])

    def test_paused_on_purpose_is_silent_and_removed_is_not(self):
        self.forget('conversations',NOW-timedelta(hours=1))
        self.jobs['conversations']['enabled']=False;self.save()
        self.assertEqual(self.found(),[])
        del self.jobs['conversations'];self.save()
        self.assertEqual(self.found(),['conversations'])

    def test_hyperactive_may_be_retired(self):
        self.forget('hyperactive');del self.jobs['hyperactive'];self.save()
        self.assertEqual(self.found(),[])

    def test_the_brief_that_never_came(self):
        self.forget('brief')
        self.assertEqual(self.found(NOW.replace(hour=8,minute=30)),[])
        self.assertEqual(self.found(),['brief'])

    def test_the_brief_that_nobody_confirmed(self):
        at=int(NOW.replace(hour=8,minute=1).timestamp())
        (self.root/'engine-events').write_text(f'{at} brief unknown\n{at+300} pulse idle\n')
        self.assertEqual(self.found(),['brief'])
        (self.root/'engine-events').write_text(f'{at-86400} brief unknown\n{at} brief filed\n')
        self.assertEqual(self.found(),[])

    def test_mail_stuck_on_one_message_though_every_run_ends_well(self):
        folder=self.home/'plugin-data/mail';folder.mkdir()
        with sqlite3.connect(folder/'continuous.sqlite') as db:
            db.execute('CREATE TABLE queue(scope,ref,received,state,attempts,resume)')
            db.execute("INSERT INTO queue VALUES('s','private-ref','','unsupported',73,0)")
        self.assertEqual(self.found(),[])
        with sqlite3.connect(folder/'continuous.sqlite') as db:db.execute("INSERT INTO queue VALUES('s','other-ref','','retry',12,0)")
        self.assertEqual(self.found(),['mail'])
        self.pulse()
        self.assertNotIn('other-ref',str(self.sent))

    def test_solving_one_stuck_message_is_no_news_about_the_other(self):
        folder=self.home/'plugin-data/mail';folder.mkdir()
        def queue(*refs):
            with sqlite3.connect(folder/'continuous.sqlite') as db:
                db.execute('DROP TABLE IF EXISTS queue');db.execute('CREATE TABLE queue(scope,ref,received,state,attempts,resume)')
                db.executemany("INSERT INTO queue VALUES('s',?,'','retry',?,0)",refs)
        told=[]
        for n,refs in enumerate(([('a',12)],[('a',40),('b',11)],[('a',60)],[('a',80),('c',10)])):
            queue(*refs);told.append(self.pulse(NOW+timedelta(minutes=5*n)))
        self.assertEqual(told,['filed','filed','idle','filed'])

    def test_one_message_in_two_queues_never_stops_the_rest(self):
        folder=self.home/'plugin-data/mail';folder.mkdir()
        with sqlite3.connect(folder/'continuous.sqlite') as db:
            db.execute('CREATE TABLE queue(scope,ref,received,state,attempts,resume)')
            db.executemany("INSERT INTO queue VALUES(?,'r','','retry',10,0)",[('s1',),('s2',)])
        self.assertEqual([self.pulse(),self.pulse(NOW+timedelta(minutes=5))],['filed','idle'])
        self.assertIn('1 correo atorado',str(self.sent))

    def test_each_stuck_message_is_told_once(self):
        folder=self.home/'plugin-data/mail';folder.mkdir()
        told=[]
        for n,refs in enumerate(([('a',20),('b',10)],[('a',25)],[('a',30),('c',90)],[('c',95)],[('a',40),('c',99)])):
            with sqlite3.connect(folder/'continuous.sqlite') as db:
                db.execute('DROP TABLE IF EXISTS queue');db.execute('CREATE TABLE queue(scope,ref,received,state,attempts,resume)')
                db.executemany("INSERT INTO queue VALUES('s',?,'','retry',?,0)",refs)
            told.append(self.pulse(NOW+timedelta(minutes=5*n)))
        # The second notice brings a new one that has been tried more often than the one already told.
        self.assertEqual(told,['filed','idle','filed','idle','idle'])
        self.assertIn('2 correos atorados',str(self.sent[-1]))

    def test_reminders_first_and_nights_silent(self):
        self.forget('conversations',NOW-timedelta(hours=1))
        Store(self.root,'me').ingest(dict(ref='x',kind='reminder',text='Sacar a Toby',state='open',due=NOW.timestamp()))
        self.pulse()
        self.assertIn('Toby',self.sent[0][1])
        self.forget('mail',NOW-timedelta(hours=1))
        self.assertEqual(self.pulse(NOW.replace(hour=23)),'idle')
        (self.root/'quiet-hours').write_text('13:00-16:00')
        self.assertEqual(self.pulse(NOW+timedelta(minutes=5)),'quiet')

    def test_the_brief_says_it_when_pulse_is_the_one_that_stopped(self):
        at=NOW.replace(day=22,hour=8)
        self.jobs['brief']['created_at']='2026-12-22T00:00:00-06:00';self.save()
        for name in ('conversations','mail','hyperactive'):
            for n in range(12):self.ran(name,at-timedelta(seconds=n*ROUTINES[name].every))
        self.assertEqual(self.pulse(at,'brief'),'filed')
        self.assertIn('Pulse',self.sent[0][1])

    def test_a_long_history_and_a_slow_base_are_bounded(self):
        at=int(NOW.timestamp())
        (self.root/'engine-events').write_text(f'{at-86400} pulse idle\n'*200000+f'{at-60} brief unknown\n')
        began=time.monotonic()
        self.assertEqual(self.found(),['brief'])
        self.assertLess(time.monotonic()-began,1)
        slow='WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n) SELECT count(*) FROM n'
        with health._read(self.home/'cron/executions.db',time.monotonic()+9) as db,self.assertRaises(sqlite3.OperationalError):
            db.execute(slow).fetchone()
        self.assertLess(time.monotonic()-began,5)

    def test_huge_records_are_not_read_whole(self):
        (self.home/'cron/jobs.json').write_text('{"jobs":[],"x":"'+'a'*(4<<20)+'"}')
        (self.root/'daily-errors').write_text('x\n'*3000000)
        read,whole=Path.read_text,[]
        with patch.object(Path,'read_text',lambda p,*a,**k:whole.append(p.name) or read(p,*a,**k)):
            self.assertEqual(self.found(),[])
        self.assertEqual(whole,[])
        self.assertIn('health_schedule ValueError',health._tail(self.root/'daily-errors')[-1])

    def test_all_of_it_fits_in_the_time_it_is_given(self):
        slow='WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n) SELECT count(*) FROM n'
        def stall(home,root,now,end):
            with health._read(self.home/'cron/executions.db',end) as db:db.execute(slow).fetchone()
        began=time.monotonic()
        with patch.multiple(health,_schedule=stall,_brief_receipt=stall,_mail_queue=stall):
            self.assertEqual(problems(self.home,self.root,NOW.timestamp(),.4),[])
        self.assertLess(time.monotonic()-began,1)
        self.forget('conversations',NOW-timedelta(hours=1))
        self.assertEqual(problems(self.home,self.root,NOW.timestamp(),0),[])

    def test_a_broken_record_never_stops_reminders(self):
        (self.home/'cron/jobs.json').write_text('{')
        (self.home/'cron/executions.db').write_bytes(b'x'*200)
        self.assertEqual(self.found(),[])
        self.assertEqual(self.pulse(),'idle')
        self.assertTrue((self.root/'daily-errors').exists())


if __name__=='__main__':unittest.main()
