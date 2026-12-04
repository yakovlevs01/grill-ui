#!/usr/bin/env python3
"""Tests for UI-agnostic lifecycle entrypoint (grill.py) and frontend adapters."""
import argparse
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import grill
import grill_herdr as h
import grill_ui as g
from frontends import ADAPTERS, herdr_mod, herdr_tab, manual, recorded_frontend, resolve_frontend


class FrontendResolutionTests(unittest.TestCase):
    def test_auto_resolution_and_recorded_frontend_pinning(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp)
            # Outside Herdr -> manual.
            with patch.dict(os.environ, {}, clear=True):
                self.assertIs(resolve_frontend(session, 'auto'), manual)
            # Legacy Herdr -> herdr-tab.
            with patch.dict(os.environ, {'HERDR_ENV': '1'}, clear=True):
                self.assertIs(resolve_frontend(session, 'auto'), herdr_tab)
            # Herdr app with mod auto-select -> herdr-mod; without -> herdr-tab.
            with patch.dict(os.environ, {'HC_TERMINAL_ID': 't1'}, clear=True):
                with patch.object(herdr_mod, 'can_auto_select', return_value=True):
                    self.assertIs(resolve_frontend(session, 'auto'), herdr_mod)
                with patch.object(herdr_mod, 'can_auto_select', return_value=False):
                    self.assertIs(resolve_frontend(session, 'auto'), herdr_tab)
            # GRILL_UI env overrides auto-detection for new sessions.
            with patch.dict(os.environ, {'HC_TERMINAL_ID': 't1', 'GRILL_UI': 'herdr-tab'}, clear=True):
                with patch.object(herdr_mod, 'can_auto_select', return_value=True):
                    self.assertIs(resolve_frontend(session, 'auto'), herdr_tab)
            # Legacy herdr.json pins session to herdr-tab.
            g.write(session / 'herdr.json', {'backend': 'hc'})
            self.assertEqual(recorded_frontend(session), 'herdr-tab')
            with patch.dict(os.environ, {}, clear=True):
                self.assertIs(resolve_frontend(session, 'auto'), herdr_tab)
            with self.assertRaisesRegex(ValueError, 'already opened'):
                resolve_frontend(session, 'herdr-mod')
            # frontend.json takes precedence.
            g.write(session / 'frontend.json', {'frontend': 'herdr-mod'})
            self.assertEqual(recorded_frontend(session), 'herdr-mod')
            self.assertIs(resolve_frontend(session, 'auto'), herdr_mod)


class HerdrModFrontendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.session = self.root / 'session'
        self.session.mkdir()
        doc = g.read(g.ASSETS / 'example-round.json')
        g.write(self.session / 'state.json',
                g.new_state(doc, {'harness': 'codex', 'model': 'm1', 'effort': 'high', 'source': 'test'}, str(self.root)))
        self.owner = {'backend': 'hc', 'host': h.socket.gethostname(), 'socket': '/run/hc.sock',
                      'env': {'HC_TERMINAL_SOCKET': '/run/hc.sock'}, 'hc': '', 'workspace': 'sp1',
                      'parent_tab': 'tb1', 'parent_terminal': 't7', 'parent_created': 100}
        self.document = {
            'version': 1, 'active': 'sp1', 'other_root': 'keep',
            'spaces': [{'id': 'sp1', 'active': 'tb1', 'tabs': [
                {'id': 'tb1', 'name': 'Parent', 'root': {
                    'id': 'tb1', 'type': 'row', 'children': [
                        {'id': 'p1', 'type': 'block', 'content': {'terminal': 't7'}}
                    ]
                }}
            ]}]
        }
        self.version = 1

    def tearDown(self):
        self.tmp.cleanup()

    def rpc(self, method, params, env):
        if method == 'doc.get':
            return {'value': copy.deepcopy(self.document), 'version': self.version}
        self.assertEqual(method, 'doc.set')
        self.assertEqual(params['version'], self.version)
        self.document = copy.deepcopy(params['value'])
        self.version += 1
        return {'version': self.version}

    def test_open_reuses_pane_beside_agent_and_finish_prunes_only_own_pane(self):
        with patch.dict(os.environ, {'HC_TERMINAL_ID': 't7'}, clear=False), \
             patch.object(h, 'hc_context', return_value=dict(self.owner)), \
             patch.object(h, 'hc_rpc', self.rpc), \
             patch.object(herdr_mod, 'ensure_server'), \
             patch.object(herdr_mod, 'herdr_app_home', return_value=self.root / 'no-app-home'), \
             patch.object(herdr_mod, 'DATA', self.root / 'data'):
            opened = herdr_mod.open_frontend(self.session)
            self.assertEqual(opened['frontend'], 'herdr-mod')
            self.assertEqual(opened['place'], 'pane')
            self.assertEqual(opened['tab'], 'tb1')
            self.assertFalse(opened['reused'])
            self.assertFalse(opened['focused'])
            self.assertTrue(opened['tab_registered'] and opened['named'])
            # Layout has our mod pane beside the parent terminal in tb1; parent name & focus untouched.
            tabs = self.document['spaces'][0]['tabs']
            self.assertEqual(len(tabs), 1)
            self.assertEqual(tabs[0]['name'], 'Parent')
            children = tabs[0]['root']['children']
            self.assertEqual(len(children), 2)
            self.assertEqual(children[0]['content'], {'terminal': 't7'})
            self.assertEqual(children[1]['content'], {
                'mod': 'grill-ui',
                'props': {'session': str(self.session), 'host': h.socket.gethostname()},
            })
            self.assertEqual(self.document['spaces'][0]['active'], 'tb1')
            # notify.json recorded for server-side agent wakeup.
            notify = g.read(self.session / 'notify.json')
            self.assertEqual(notify['backend'], 'hc')
            self.assertEqual(notify['parent_terminal'], 't7')
            # alive() sees our mod pane.
            self.assertTrue(herdr_mod.alive(self.session))
            # Repeat open reuses pane without creating duplicates.
            again = herdr_mod.open_frontend(self.session)
            self.assertTrue(again['reused'])
            self.assertEqual(again['pane'], opened['pane'])
            self.assertEqual(len(self.document['spaces'][0]['tabs'][0]['root']['children']), 2)
            # If user closes the mod pane, open creates a fresh pane beside parent.
            self.document['spaces'][0]['tabs'][0]['root']['children'].pop()
            self.assertFalse(herdr_mod.alive(self.session))
            reopened = herdr_mod.open_frontend(self.session)
            self.assertFalse(reopened['reused'])
            self.assertNotEqual(reopened['pane'], opened['pane'])
            # Mark round submitted so finish is allowed.
            store = g.Store(self.session)
            for qid in store.state['answers']:
                store.answer(qid, {'selected': [], 'text': 'done', 'confirmed': True})
            store.submit()
            with patch.object(herdr_mod, 'stop_server_and_finish') as stop:
                done = herdr_mod.close_frontend(self.session)
            stop.assert_called_once_with(self.session)
            self.assertTrue(done['finished'])
            self.assertIsNone(done['layout_error'])
            # Parent terminal pane survived intact, our mod pane is gone.
            self.assertEqual(len(self.document['spaces'][0]['tabs']), 1)
            self.assertEqual(self.document['spaces'][0]['tabs'][0]['root']['children'],
                             [{'id': 'p1', 'type': 'block', 'content': {'terminal': 't7'}}])
            # Repeat finish is idempotent.
            done2 = herdr_mod.close_frontend(self.session)
            self.assertTrue(done2['already_finished'])

    def test_place_tab_opens_separate_tab_and_cas_conflict_retry_removes_empty_tab(self):
        raced = []
        def conflicting_rpc(method, params, env):
            if method == 'doc.set' and not raced:
                raced.append(True)
                self.document['concurrent'] = 'kept'
                self.version += 1
                raise ValueError('doc.set: conflict: version mismatch')
            return self.rpc(method, params, env)

        with patch.dict(os.environ, {'HC_TERMINAL_ID': 't7'}, clear=False), \
             patch.object(h, 'hc_context', return_value=dict(self.owner)), \
             patch.object(h, 'hc_rpc', conflicting_rpc), \
             patch.object(herdr_mod, 'ensure_server'), \
             patch.object(herdr_mod, 'herdr_app_home', return_value=self.root / 'no-app-home'), \
             patch.object(herdr_mod, 'DATA', self.root / 'data'):
            opened = herdr_mod.open_frontend(self.session, argparse.Namespace(place='tab'))
            self.assertEqual(opened['place'], 'tab')
            self.assertEqual(len(raced), 1)
            self.assertEqual(self.document['concurrent'], 'kept')
            self.assertEqual(len(self.document['spaces'][0]['tabs']), 2)
            self.assertEqual(self.document['spaces'][0]['tabs'][1]['name'], 'Grill')
            store = g.Store(self.session)
            for qid in store.state['answers']:
                store.answer(qid, {'selected': [], 'text': 'done', 'confirmed': True})
            store.submit()
            with patch.object(herdr_mod, 'stop_server_and_finish'):
                herdr_mod.close_frontend(self.session)
            # Empty Grill tab removed cleanly.
            self.assertEqual(len(self.document['spaces'][0]['tabs']), 1)
            self.assertEqual(self.document['concurrent'], 'kept')

    def test_mod_install_links_and_protects_real_dir(self):
        app_home = self.root / 'herdr-app'
        fake_src = self.root / 'src-mod'
        fake_src.mkdir()
        (fake_src / 'main.js').write_text('export default class {}\n')
        with patch.object(herdr_mod, 'herdr_app_home', return_value=app_home), \
             patch.object(herdr_mod, 'mod_source_dir', return_value=fake_src):
            res = herdr_mod.install()
            self.assertFalse(res['already_installed'])
            self.assertTrue(herdr_mod.is_installed())
            self.assertEqual((app_home / 'mods/grill-ui').resolve(), fake_src.resolve())
            res2 = herdr_mod.install()
            self.assertTrue(res2['already_installed'])
            # Replace symlink with real directory -> refuses without force.
            (app_home / 'mods/grill-ui').unlink()
            (app_home / 'mods/grill-ui').mkdir()
            with self.assertRaisesRegex(ValueError, 'not a symlink'):
                herdr_mod.install(force=False)


class ManualFrontendAndCliTests(unittest.TestCase):
    def test_grill_cli_manual_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            session = root / 'session'
            bindir = root / 'bin'
            bindir.mkdir()
            (bindir / 'codex').write_text('#!/bin/sh\nexit 0\n')
            (bindir / 'codex').chmod(0o700)
            env = {k: v for k, v in os.environ.items() if not k.startswith(('HC_', 'HERDR_', 'GRILL_'))}
            env['PATH'] = str(bindir) + os.pathsep + env.get('PATH', '')
            script = str(Path(__file__).resolve().parent / 'grill.py')

            def run_cli(*args):
                proc = subprocess.run([sys.executable, script, *args], env=env,
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                return json.loads(proc.stdout)

            init_res = run_cli('init', '--round', str(g.ASSETS / 'example-round.json'),
                               '--session', str(session), '--cwd', str(root),
                               '--harness', 'codex', '--model', 'm1', '--effort', 'high')
            self.assertEqual(init_res['session'], str(session))
            opened = run_cli('open', '--session', str(session), '--ui', 'manual')
            self.assertEqual(opened['frontend'], 'manual')
            self.assertTrue(opened['url'].startswith('http://127.0.0.1:'))
            self.assertFalse(opened['notify_configured'])
            st = run_cli('status', '--session', str(session))
            self.assertEqual(st['frontend'], 'manual')
            self.assertFalse(st['submitted'])
            # Answer and submit via HTTP Client, then finish via grill.py.
            from grill_client import Client
            api = Client(session)
            state = api.request('/api/state')
            for q in state['rounds'][0]['questions']:
                opt = [q['options'][0]['id']] if q.get('options') else []
                api.request('/api/answer', {'question_id': q['id'], 'selected': opt, 'text': 'yes', 'confirmed': True})
            api.request('/api/submit', {})
            finished = run_cli('finish', '--session', str(session))
            self.assertTrue(finished['finished'])
            self.assertEqual(finished['frontend'], 'manual')
            self.assertFalse(api.healthy())


if __name__ == '__main__':
    unittest.main()
