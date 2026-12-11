"""Live toggles, persisted configuration, and real auth dependencies."""
import asyncio
import importlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.auth import dependencies
from src.api.auth.jwt_session import JwtSessionService
from src.api.audit.dependencies import get_audit_writer

NAMES = ('adsb', 'acars', 'dab', 'p2000', 'pagers', 'pocsag', 'rtl433')


def listener_for(name):
    module = importlib.import_module(f'apps.{name}.backend.listener')
    return next(v for k, v in vars(module).items()
                if k.endswith('Listener') and isinstance(v, type))()


class ToggleTests(unittest.IsolatedAsyncioTestCase):
    async def test_toggle_changes_watchdog_without_restarting_process(self):
        for name in NAMES:
            with self.subTest(plugin=name):
                listener = listener_for(name)
                self.assertFalse(listener.status()['keep_running'])
                listener.set_keep_running(True)
                self.assertIsNone(listener._proc)  # no boot/start side effect
                proc = mock.Mock(returncode=None)
                listener._proc = proc
                listener.set_keep_running(False)
                task = listener._idle_task
                self.assertIsNotNone(task)
                self.assertGreater(listener._last_poll_at, 0)
                listener.set_keep_running(False)
                self.assertIs(listener._idle_task, task)
                listener.set_keep_running(True)
                await asyncio.gather(task, return_exceptions=True)
                self.assertIsNone(listener._idle_task)
                self.assertIs(listener._proc, proc)


class AdsbMetricPreferenceTests(unittest.IsolatedAsyncioTestCase):
    """Start saves the units the receiver actually runs with; a reload gets them back.

    Only the process boundary is faked: the real listener's start(), the real
    routes and the real local.yaml writer all run.
    """

    def setUp(self):
        from src.audio import sdr_registry
        self.sdr = sdr_registry
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'local.yaml'
        self.path.write_text(yaml.safe_dump({'plugins': {'adsb': {'enabled': True}}}), 'utf-8')
        self.patches = [
            mock.patch('shutil.which', return_value='/usr/bin/dump1090'),
            mock.patch('src.config._get_local_yaml_path', return_value=self.path),
        ]
        for p in self.patches:
            p.start()
        self.routes = importlib.import_module('apps.adsb.backend.routes')
        self.listener = listener_for('adsb')
        self.listener._start_locked_retrying = self._fake_process
        self.routes.init_routes(self.listener)   # also gives each test its own lock
        app = FastAPI()
        app.include_router(self.routes.router)
        jwt = JwtSessionService(secret='test-secret-' * 8, expiry_minutes=10, session_version=1)
        dependencies.init_auth(jwt)
        self.headers = {'Authorization': 'Bearer ' + jwt.issue('admin', 'admin')}
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
        self.start_delay = 0

    async def asyncTearDown(self):
        await self.client.aclose()

    def tearDown(self):
        self.routes.reset_routes()
        dependencies.reset_auth()
        self.sdr._owner = None
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    async def _fake_process(self):
        """Stands in for spawning dump1090: takes a moment, then 'runs'."""
        await asyncio.sleep(self.start_delay)
        self.listener._proc = mock.Mock(returncode=None)

    async def _start(self, metric):
        return await self.client.post('/api/adsb/start', headers=self.headers, json={'metric': metric})

    def _saved(self):
        return yaml.safe_load(self.path.read_text())['plugins']['adsb']

    def _after_reload(self):
        """A fresh listener built the way Meshpoint builds it at start-up from local.yaml."""
        from apps.adsb.backend import register

        class Reg:
            config = self._saved()
            built = None

            def add_router(self, router):
                pass

            def add_listener(self, name, build, wire=None):
                self.built = build

        reg = Reg()
        register(reg)
        return reg.built()

    async def test_retry_after_a_failed_start_saves_the_units(self):
        self.sdr._owner = 'pagers'   # the dongle is busy, so the first Start is refused
        self.assertEqual((await self._start(False)).status_code, 503)
        self.assertNotIn('metric', self._saved())
        self.assertTrue(self.listener.status()['metric'])   # the failed try changed nothing
        self.sdr._owner = None
        res = await self._start(False)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertFalse(res.json()['metric'])
        self.assertIs(self._saved()['metric'], False)
        self.assertFalse(self._after_reload().status()['metric'])   # a restart keeps imperial

    async def test_overlapping_starts_save_the_units_actually_running(self):
        for first, second in ((False, True), (True, False)):
            with self.subTest(first=first, second=second):
                self.setUp()
                try:
                    self.start_delay = 0.05
                    a, b = await asyncio.gather(self._start(first), self._start(second))
                    self.assertEqual((a.status_code, b.status_code), (200, 200))
                    running = self.listener.status()['metric']
                    self.assertEqual(running, first)   # the request that got there first
                    self.assertEqual(a.json()['metric'], running)
                    self.assertEqual(b.json()['metric'], running)   # the loser reports what is running
                    self.assertIs(self._saved()['metric'], running)
                    self.assertEqual(self._after_reload().status()['metric'], running)
                finally:
                    await self.client.aclose()
                    self.tearDown()

    async def test_unchanged_units_are_written_once(self):
        with mock.patch.object(self.routes, '_persist_setting') as save:
            await self._start(False)
            await self._start(False)   # already running: nothing new to save
            self.assertEqual(save.call_count, 1)

    async def test_failed_save_does_not_fail_start_and_is_retried(self):
        with mock.patch.object(self.routes, '_persist_setting', side_effect=PermissionError('denied')):
            self.assertEqual((await self._start(False)).status_code, 200)
        self.assertNotIn('metric', self._saved())
        await self._start(False)   # the next Start saves it
        self.assertIs(self._saved()['metric'], False)

    async def test_start_that_does_not_come_up_saves_nothing(self):
        async def dies():
            self.listener._proc = mock.Mock(returncode=1)
        self.listener._start_locked_retrying = dies
        res = await self._start(False)
        self.assertFalse(res.json()['running'])
        self.assertNotIn('metric', self._saved())


class RouteTests(unittest.TestCase):
    def test_auth_persistence_validation_and_failed_save(self):
        for name in NAMES:
            with self.subTest(plugin=name), tempfile.TemporaryDirectory() as tmp:
                routes = importlib.import_module(f'apps.{name}.backend.routes')
                listener = listener_for(name)
                routes.init_routes(listener)
                app = FastAPI()
                app.include_router(routes.router)
                audit = mock.MagicMock()
                app.dependency_overrides[get_audit_writer] = lambda: audit
                jwt = JwtSessionService(secret='test-secret-' * 8, expiry_minutes=10, session_version=1)
                dependencies.init_auth(jwt)
                path = Path(tmp) / 'local.yaml'
                initial = {'plugins': {name: {'enabled': True, 'device': '2'},
                                       'other': {'enabled': False}}, 'device': {'name': 'retained'}}
                path.write_text(yaml.safe_dump(initial), 'utf-8')
                with mock.patch('src.config._get_local_yaml_path', return_value=path), TestClient(app) as client:
                    url = f'/api/{name}/keep-running'
                    self.assertEqual(client.put(url, json={'keep_running': True}).status_code, 401)
                    viewer = {'Authorization': 'Bearer ' + jwt.issue('viewer', 'viewer')}
                    admin = {'Authorization': 'Bearer ' + jwt.issue('admin', 'admin')}
                    self.assertEqual(client.put(url, headers=viewer, json={'keep_running': True}).status_code, 403)
                    self.assertEqual(client.put(url, headers=admin, json={'keep_running': 'false'}).status_code, 422)
                    self.assertEqual(yaml.safe_load(path.read_text()), initial)
                    result = client.put(url, headers=admin, json={'keep_running': True})
                    self.assertEqual(result.status_code, 200, result.text)
                    self.assertTrue(listener.status()['keep_running'])
                    initial['plugins'][name]['keep_running'] = True
                    self.assertEqual(yaml.safe_load(path.read_text()), initial)
                    with mock.patch.object(routes, '_persist_keep_running', side_effect=PermissionError('denied')):
                        self.assertEqual(client.put(url, headers=admin, json={'keep_running': False}).status_code, 403)
                    self.assertTrue(listener.status()['keep_running'])
                    audit.timed_action.assert_called()
                routes.reset_routes()
                dependencies.reset_auth()
