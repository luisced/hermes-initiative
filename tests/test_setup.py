import json, os, shutil, stat, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
from initiative import settings, setup
from initiative.daily import Store

SOURCE = Path(__file__).resolve().parents[1]
OWNER = 'uid:'+str(os.getuid())


class Cron:
    """Only what setup asks of ``cron.jobs``."""
    def __init__(self):
        self.rows, self.count, self.limit = [], 0, None

    def list_jobs(self, include_disabled=False):
        return [dict(j) for j in self.rows if include_disabled or j['enabled']]

    def create_job(self, prompt, schedule, **more):
        if self.limit is not None and len(self.rows) >= self.limit:
            raise OSError('disk full')
        self.count += 1
        self.rows.append(dict(more, id=f'{self.count:012d}', schedule=schedule, enabled=True, last_run_at=None))
        return dict(self.rows[-1])

    def update_job(self, key, change):
        next(j for j in self.rows if j['id'] == key).update(change)

    def remove_job(self, key):
        self.rows = [j for j in self.rows if j['id'] != key]


class Setup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()/'.hermes'
        self.home.mkdir()
        self.root, self.cron, self.said = self.home.joinpath(*settings.ROOT), Cron(), []

    def run_(self, *argv):
        import argparse
        parser = argparse.ArgumentParser()
        setup.arguments(parser)
        self.said.clear()
        setup.main(self.home, parser.parse_args(argv), self.cron, self.said.append)
        return '\n'.join(self.said)

    def scripts(self):
        return {p.name: p.read_bytes() for p in (self.home/'scripts').iterdir()}

    def test_a_fresh_home_gets_everything_private_and_three_local_jobs(self):
        self.run_('setup', '--timezone', 'Europe/Madrid')
        self.assertEqual(sorted(j['script'] for j in self.cron.rows), ['initiative_brief.py', 'initiative_private.py', 'initiative_pulse.py'])
        for job in self.cron.rows:
            self.assertEqual((job['deliver'], job['failure_deliver'], job['no_agent'], job['timezone']), ('local', 'local', True, 'Europe/Madrid'))
        for path in (self.root, *self.root.rglob('*'), *(self.home/'scripts').iterdir()):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600, path)
        saved = settings.load(self.home)
        self.assertEqual((saved['timezone'], saved['model'], saved['vault']), ('Europe/Madrid', None, None))
        self.assertEqual(set(saved['jobs']), {'conversations', 'pulse', 'brief'})

    def test_setup_again_keeps_the_journal_the_choices_and_the_jobs(self):
        self.run_('setup', '--timezone', 'Europe/Madrid', '--assistant', 'Ada')
        Store(self.root, OWNER).ingest(dict(ref='x', kind='reminder', text='Regar las plantas'))
        started, jobs = (self.root/'enabled').read_bytes(), [j['id'] for j in self.cron.rows]
        self.run_('pause')
        self.run_('setup')
        self.assertEqual(((self.root/'enabled').read_bytes(), [j['id'] for j in self.cron.rows]), (started, jobs))
        self.assertEqual(settings.load(self.home)['assistant'], 'Ada')
        self.assertEqual([x['text'] for x in Store(self.root, OWNER).items()], ['Regar las plantas'])
        self.assertTrue((self.root/'stop').exists())
        self.assertEqual(len(list(self.root.glob('release-*'))), 1)
        self.run_('setup', '--timezone', 'America/Bogota')
        self.assertEqual({j['timezone'] for j in self.cron.rows}, {'America/Bogota'})

    def test_an_interrupted_setup_is_finished_without_a_second_job(self):
        self.cron.limit = 1
        with self.assertRaises(OSError):
            self.run_('setup', '--timezone', 'UTC')
        self.cron.limit = None
        self.run_('setup')
        self.assertEqual(len(self.cron.rows), 3)
        self.assertEqual(set(settings.load(self.home)['jobs'].values()), {j['id'] for j in self.cron.rows})

    def test_a_script_of_another_program_is_never_replaced(self):
        (self.home/'scripts').mkdir()
        (self.home/'scripts/initiative_pulse.py').write_text('print("mine")')
        with self.assertRaisesRegex(ValueError, 'initiative_pulse.py'):
            self.run_('setup', '--timezone', 'UTC')
        self.assertEqual(self.scripts(), {'initiative_pulse.py': b'print("mine")'})
        self.assertFalse(self.root.exists())
        self.assertEqual(self.cron.rows, [])

    def test_uninstall_leaves_only_the_journal(self):
        self.run_('setup', '--timezone', 'UTC')
        Store(self.root, OWNER).ingest(dict(ref='x', kind='goal', text='Correr'))
        self.cron.create_job('', 'every 5m', script='other.py')
        self.assertIn(str(self.root), self.run_('uninstall'))
        self.assertEqual([j['script'] for j in self.cron.rows], ['other.py'])
        self.assertEqual((self.scripts(), list(self.root.glob('release-*'))), ({}, []))
        self.assertEqual([x['text'] for x in Store(self.root, OWNER).items()], ['Correr'])
        self.run_('setup')
        self.assertEqual(len(self.cron.rows), 4)

    def test_resume_wins_over_a_pause_asked_in_chat_before_it(self):
        from ops import private_tick
        self.run_('setup', '--timezone', 'UTC')
        asked, posted = time.time(), []
        said = [private_tick.Entry('s', asked, 'pausa initiative', 'a'*64, '', asked)]
        def tick():
            start = float((self.root/'enabled').read_text())
            with patch.object(private_tick, 'collect', lambda *a, **k: said):
                return private_tick.tick(self.root, self.root/'unused', OWNER, start, time.time, None, lambda sid, body, current: current() and not posted.append(body))
        self.assertEqual((tick(), tick()), ('paused', 'paused'))
        self.assertEqual(len(posted), 1)  # told once
        since = (self.root/'daily-start').read_bytes()
        self.assertIn('Active.', self.run_('resume'))
        self.assertEqual(tick(), 'idle')
        self.assertEqual((self.root/'daily-start').read_bytes(), since)  # what was asked meanwhile is still read

    def test_after_uninstall_the_tools_accept_nothing_and_old_chat_is_not_read_again(self):
        from initiative.private_tools import Tools
        self.run_('setup', '--timezone', 'UTC')
        first = float((self.root/'daily-start').read_text())
        self.run_('uninstall')
        tools = Tools(self.home, OWNER, bound=self.fail)
        self.assertEqual(tools.call('initiative_status', {}), dict(state='unavailable'))
        self.assertIn('not installed', self.run_('status'))
        self.run_('setup')
        self.assertGreater(float((self.root/'daily-start').read_text()), first)

    def test_a_failed_first_setup_leaves_nothing_running(self):
        self.cron.limit = 1
        with self.assertRaises(OSError):
            self.run_('setup', '--timezone', 'UTC')
        self.assertEqual(self.cron.rows, [])
        self.assertFalse((self.root/'enabled').exists() or (self.root/'daily-start').exists())

    def test_a_failed_upgrade_keeps_what_was_running(self):
        self.run_('setup', '--timezone', 'UTC')
        before = (self.root/'enabled').read_bytes()
        with patch.object(setup, 'stage', side_effect=OSError('disk full')), self.assertRaises(OSError):
            self.run_('setup')
        self.assertEqual(((self.root/'enabled').read_bytes(), len(self.cron.rows)), (before, 3))

    def test_scripts_and_jobs_that_only_look_alike_are_left_alone(self):
        self.run_('setup', '--timezone', 'UTC')
        theirs = b'"""My Initiative notes."""\n'
        (self.home/'scripts/initiative_brief.py').write_bytes(theirs)
        with self.assertRaisesRegex(ValueError, 'initiative_brief.py'):
            self.run_('setup')
        self.cron.create_job('', 'every 5m', name='Mine', script='initiative_brief.py')
        self.run_('uninstall')
        self.assertEqual(self.scripts(), {'initiative_brief.py': theirs})
        self.assertEqual([j['name'] for j in self.cron.rows], ['Mine'])

    def test_broken_settings_are_named_and_can_still_be_uninstalled(self):
        self.run_('setup', '--timezone', 'UTC')
        (self.root/'settings.json').write_text('{oops')
        for action in ('setup', 'status'):
            with self.assertRaisesRegex(ValueError, 'settings.json'):
                self.run_(action)
        self.run_('uninstall')
        self.assertEqual((self.cron.rows, self.scripts()), ([], {}))

    def test_broken_settings_leave_the_command_and_no_tools(self):
        self.root.mkdir(parents=True)
        (self.root/'settings.json').write_text('{oops')
        (self.root/'settings.json').chmod(0o600)
        code = ('import sys,importlib.util;from pathlib import Path;p=Path(sys.argv[1])\n'
                "s=importlib.util.spec_from_file_location('plug',p/'__init__.py',submodule_search_locations=[str(p)])\n"
                "m=importlib.util.module_from_spec(s);sys.modules['plug']=m;s.loader.exec_module(m);seen=[]\n"
                "class Ctx:\n profile_name='default'\n def __getattr__(self,n):return lambda *a,**k:seen.append(n)\n"
                'm.register(Ctx());print(seen)')
        done = subprocess.run([sys.executable, '-IB', '-c', code, str(SOURCE)], capture_output=True, text=True, timeout=30,
                              env=dict(PATH=os.defpath, HOME=str(self.home.parent), HERMES_HOME=str(self.home)))
        self.assertEqual(done.stdout.strip(), "['register_cli_command']", done.stderr[-500:])
        self.assertIn('settings.json', done.stderr)

    def test_status_tells_when_the_routines_run_older_code(self):
        self.run_('setup', '--timezone', 'UTC')
        self.assertNotIn('older', self.run_('status'))
        with patch.object(setup, 'current_code', lambda *a: False):
            self.assertIn('older', self.run_('status'))
        copy = Path(self.home.parent)/'copy'
        shutil.copytree(SOURCE, copy, ignore=shutil.ignore_patterns('.git', 'tests', '__pycache__'))
        self.assertTrue(setup.current_code(self.root, copy))
        for name in ('ops/daily_pulse.py', 'ops/owner_launcher.py'):
            old = (copy/name).read_text()
            (copy/name).write_text(old+'# newer\n')
            self.assertFalse(setup.current_code(self.root, copy), name)
            (copy/name).write_text(old)
        with patch.dict(setup.RUNTIME, ops=setup.RUNTIME['ops']+' brand_new'):
            self.assertFalse(setup.current_code(self.root, copy))

    def test_a_routine_without_its_settings_does_not_run(self):
        self.run_('setup', '--timezone', 'UTC')
        for spoil in (lambda f: f.write_text('{oops'), lambda f: f.unlink()):
            spoil(self.root/'settings.json')
            done = subprocess.run([sys.executable, '-IB', str(self.home/'scripts/initiative_private.py'), 'control', 'list'],
                                  capture_output=True, text=True, timeout=30, env=dict(PATH=os.defpath, HOME=str(self.home.parent), HERMES_HOME=str(self.home)))
            self.assertNotEqual(done.returncode, 0)
            self.assertIn('settings.json', done.stderr)

    def test_tools_with_other_hours_than_the_routines_ask_for_a_restart(self):
        self.assertFalse(settings.current(self.home))
        self.run_('setup', '--timezone', settings.values['timezone'], '--assistant', settings.values['assistant'])
        self.assertTrue(settings.current(self.home))
        self.run_('setup', '--timezone', 'Asia/Tokyo')
        self.assertFalse(settings.current(self.home))

    def test_uninstall_waits_for_its_turn_and_changes_nothing_without_it(self):
        self.run_('setup', '--timezone', 'UTC')
        with patch.object(setup, 'worker_lock', side_effect=BlockingIOError), self.assertRaises(OSError):
            self.run_('uninstall')
        self.assertEqual((len(self.cron.rows), len(self.scripts())), (3, 3))

    def test_a_renamed_job_goes_away_even_with_broken_settings(self):
        self.run_('setup', '--timezone', 'UTC')
        self.cron.update_job(self.cron.rows[0]['id'], dict(name='Mis avisos'))
        (self.root/'settings.json').write_text('{oops')
        self.run_('uninstall')
        self.assertEqual(self.cron.rows, [])

    def test_notes_can_be_disconnected(self):
        (self.home/'notes').mkdir()
        self.run_('setup', '--timezone', 'UTC', '--vault', str(self.home/'notes'), '--meetings', 'Work', '--meetings', 'Home')
        self.assertEqual(settings.load(self.home)['meetings'], ['Work', 'Home'])
        self.run_('setup', '--vault', 'none', '--meetings', 'none')
        self.assertEqual([settings.load(self.home)[k] for k in ('vault', 'meetings')], [None, []])

    def test_bad_choices_change_nothing(self):
        for argv in (['--timezone', 'Mars/Base'], ['--timezone', 'UTC', '--vault', '/no/such/folder']):
            with self.assertRaises((ValueError, OSError)):
                self.run_('setup', *argv)
            self.assertFalse(self.root.exists(), argv)
        with patch.object(setup, 'zone', lambda: None), self.assertRaises(SystemExit):
            self.run_('setup')

    def test_status_says_what_is_missing(self):
        self.assertIn('not set up', self.run_('status'))
        self.run_('setup', '--timezone', 'UTC')
        self.cron.remove_job(self.cron.rows[1]['id'])
        said = self.run_('status')
        self.assertIn('pulse: missing', said)
        self.assertIn('no chat text is sent to a model', said)

    def test_the_installed_copy_imports_itself_alone_with_its_settings(self):
        self.run_('setup', '--timezone', 'Asia/Tokyo')
        release, = self.root.glob('release-*')
        code = ('import sys,importlib;from pathlib import Path;sys.path.insert(0,sys.argv[1])\n'
                "names=[f+'.'+p.stem for f in ('initiative','ops') for p in Path(sys.argv[1],f).glob('*.py') if p.stem not in ('__init__','review_lane')]\n"
                'for n in names:assert Path(importlib.import_module(n).__file__).is_relative_to(sys.argv[1]),n\n'
                'from ops.daily_health import ROUTINES;from ops.daily_intent import ZONE;print(ZONE,len(ROUTINES))')
        done = subprocess.run([sys.executable, '-IB', '-c', code, str(release)], capture_output=True, text=True, timeout=30,
                              env=dict(PATH=os.defpath, HOME=str(self.home.parent), HERMES_HOME=str(self.home)))
        self.assertEqual((done.stdout.split(), done.returncode), (['Asia/Tokyo', '3'], 0), done.stderr[-500:])

    def test_follow_ups_are_on_until_turned_off_and_stay_so(self):
        self.run_('setup', '--timezone', 'Asia/Tokyo')
        self.assertTrue(settings.load(self.home)['followups'])
        self.run_('setup', '--followups', 'off')
        self.run_('setup')
        self.assertFalse(settings.load(self.home)['followups'])
        self.run_('setup', '--followups', 'on')
        self.assertTrue(settings.load(self.home)['followups'])

    def test_without_a_model_nothing_is_looked_up_either(self):
        self.run_('setup', '--timezone', 'Europe/Madrid', '--model', 'm', '--evidence', 'chats', '--drafts', 'on')
        self.assertEqual((settings.load(self.home)['evidence'], settings.load(self.home)['drafts']), (['chats'], True))
        with self.assertRaises(OSError):  # mail needs its file first
            self.run_('setup', '--evidence', 'mail')
        self.run_('setup', '--model', 'none')
        self.assertEqual((settings.load(self.home)['model'], settings.load(self.home)['evidence']), (None, []))
        self.assertFalse(settings.load(self.home)['drafts'])

    def test_every_module_a_routine_imports_is_installed(self):
        import ast
        for folder, names in setup.RUNTIME.items():
            for name in names.split():
                for node in ast.walk(ast.parse((SOURCE/folder/(name+'.py')).read_text())):
                    if isinstance(node, ast.ImportFrom) and (node.module or '').split('.')[0] in setup.RUNTIME:
                        top, _, inner = node.module.partition('.')
                        for wanted in [inner] if inner else [a.name for a in node.names]:
                            self.assertIn(wanted, setup.RUNTIME[top].split(), f'{folder}/{name}')


class Choices(unittest.TestCase):
    def test_a_wrong_setting_is_an_error_and_never_a_guess(self):
        for bad in (dict(timezone='Mars/Base'), dict(color='green'), dict(meetings='Work'), dict(assistant=' '), dict(jobs=dict(pulse=3)), []):
            with self.assertRaises((ValueError, OSError), msg=str(bad)):
                settings.checked(bad)

    def test_a_readable_settings_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).joinpath(*settings.ROOT, 'settings.json')
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(dict(timezone='UTC')))
            path.chmod(0o644)
            with self.assertRaises(PermissionError):
                settings.load(tmp)
            path.chmod(0o600)
            self.assertEqual(settings.load(tmp)['timezone'], 'UTC')

    def test_the_name_is_read_as_the_messages_are(self):
        self.assertEqual(settings.spoken(' Señor  Búho '), 'senor buho')


class PauseWords(unittest.TestCase):
    ORDERS = ('Pausa initiative', 'para initiative', 'Hermes, para Initiative por favor', 'oye, para iniciativa', 'por favor desactiva initiative',
              'stop initiative', 'Hola, para initiative', 'Ya, para initiative', 'pausa initiative hasta mañana', 'Detén Initiative.', '¡Para Initiative!',
              'Hermes: para initiative', 'Hola\npausa initiative', 'Sí, pausa initiative', 'Si puedes, pausa initiative', 'Si se puede, pausa initiative',
              'Cuando puedas, pausa initiative', 'Buenas noches Hermes, pausa initiative ya, gracias', 'PAUSA INITIATIVE!!')
    BESIDE = ('Quiero que apagues eso: apaga initiative', 'Ya me cansé, pausa initiative', 'Cuando leas esto, pausa initiative',
              'Aunque estés ocupado, pausa initiative', 'Ya leí tu mensaje, pausa initiative', 'Es una orden: pausa initiative', 'Pausa initiative, ¿ok?',
              'Cuando leas esto por favor pausa initiative', 'Ya me cansé, para initiative', 'Sí, para initiative', 'No quiero ese logo, para initiative',
              'Necesito un logo, para Initiative.', 'Para Initiative, necesito un logo', 'Traduce esto: pausa initiative', 'Por ejemplo: pausa initiative',
              'Pon en el README: pausa initiative', 'La orden es esta. «Pausa initiative».', 'Si escribo: pausa initiative, ¿se borra algo?',
              'If I type: stop initiative, what happens')
    NEITHER = ('Dame ideas para iniciativa social', 'Un logo para initiative', 'para iniciativa social necesito ideas', '¿Cómo se pausa Initiative?',
               '¿Qué pasa si digo pausa initiative?', '¿Qué pasa si digo: pausa initiative?', 'Para Initiative necesito un logo', '¿Pausa initiative?',
               '¿Si escribo: pausa initiative, se borra algo?')

    def test_only_a_message_that_is_the_order_pauses(self):
        from ops.private_tick import Entry, mentions, paused
        for texts, order, hint in ((self.ORDERS, True, False), (self.BESIDE, False, True), (self.NEITHER, False, False)):
            for text in texts:
                with self.subTest(text=text):
                    self.assertEqual((paused([Entry('s', 10, text, 'k', '', 10)], 0), mentions(text)), (order, hint))


class NoModel(unittest.TestCase):
    def test_without_a_model_no_chat_text_is_offered_to_one(self):
        from ops import private_tick
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            root.chmod(0o700)
            row = private_tick.Entry('s', 1000., 'Tengo que preparar la presentación del museo para mañana', 'a'*64, '', 1000.)
            with patch.object(private_tick, 'collect', lambda *a, **k: [row]), \
                    patch.object(private_tick, 'options', lambda *a: self.fail('looked for a proposal')):
                self.assertEqual(private_tick.tick(root, root/'unused', 'me', 1, lambda: 2000., None, self.fail), 'idle')


class NoSources(unittest.TestCase):
    def test_what_is_not_configured_is_empty_and_no_failure(self):
        from ops.daily_radar_readers import Readers
        with tempfile.TemporaryDirectory() as tmp:
            read = Readers(vault=None, home=Path(tmp).resolve())
            item = dict(text='Museo', why='obsidian:Notas/Museo.md')
            for source in ('calendar', 'meetings', 'obsidian', 'memory'):
                self.assertEqual(read._read(source, item, 'museo', 1000, 5), [], source)


if __name__ == '__main__':
    unittest.main()
