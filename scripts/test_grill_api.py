#!/usr/bin/env python3
"""Contract tests for the local grill-ui HTTP API and server-side agent notification."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch

import grill_notify
import grill_ui as g
import test_grill_ui


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http(session, method, path, body=None, headers=None):
    info = g.read(Path(session) / 'server.json')
    parsed = urlsplit(info['url'])
    hdrs = {'X-Grill-Token': parsed.fragment}
    if method == 'POST':
        hdrs['Content-Type'] = 'application/json'
    if headers:
        hdrs.update(headers)
    raw = None if body is None else (body.encode() if isinstance(body, str) else json.dumps(body).encode())
    req = urllib.request.Request(f'http://{parsed.netloc}{path}', data=raw, headers=hdrs, method=method)
    try:
        with _opener().open(req, timeout=5) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, json.load(exc)


class ApiContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.session = self.root / 'session'
        self.session.mkdir(mode=0o700)
        doc = g.read(g.ASSETS / 'example-round.json')
        g.write(self.session / 'state.json',
                g.new_state(doc, {'harness': 'codex', 'model': 'm1', 'effort': 'high', 'source': 'test'}, str(self.root)))
        bindir = self.root / 'bin'
        bindir.mkdir()
        (bindir / 'codex').write_text('#!/bin/sh\nexit 0\n')
        (bindir / 'codex').chmod(0o700)
        env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ.get('PATH', ''))
        self.proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve().parent / 'grill_ui.py'),
             'serve', '--session', str(self.session)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if (self.session / 'server.json').exists():
                try:
                    code, data = _http(self.session, 'GET', '/api/health')
                    if code == 200 and data.get('session') == str(self.session):
                        return
                except OSError:
                    pass
            time.sleep(.05)
        self.fail('Server did not become healthy')

    def tearDown(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        for stream in (self.proc.stdout, self.proc.stderr):
            if stream and not stream.closed:
                stream.close()
        self.tmp.cleanup()

    def test_auth_origin_content_type_and_404(self):
        # Missing Origin is allowed (native/TUI/Herdr mod clients).
        code, health = _http(self.session, 'GET', '/api/health')
        self.assertEqual(code, 200)
        self.assertEqual(health['session'], str(self.session))
        # Same-origin browser requests are allowed; foreign origins are rejected.
        info = g.read(self.session / 'server.json')
        netloc = urlsplit(info['url']).netloc
        code, _ = _http(self.session, 'GET', '/api/health', headers={'Origin': f'http://{netloc}'})
        self.assertEqual(code, 200)
        code, err = _http(self.session, 'GET', '/api/health', headers={'Origin': 'http://evil.example'})
        self.assertEqual(code, 403)
        self.assertIn('Cross-origin', err['error'])
        # Wrong token rejected.
        code, err = _http(self.session, 'GET', '/api/state', headers={'X-Grill-Token': 'wrong'})
        self.assertEqual(code, 403)
        # Wrong Content-Type rejected on POST.
        code, err = _http(self.session, 'POST', '/api/submit', body='{}', headers={'Content-Type': 'text/plain'})
        self.assertEqual(code, 400)
        self.assertIn('Expected JSON', err['error'])
        # Unknown endpoints return 404.
        code, _ = _http(self.session, 'GET', '/api/nope')
        self.assertEqual(code, 404)
        code, _ = _http(self.session, 'POST', '/api/nope', body={'question_id': 'Q1'})
        self.assertEqual(code, 404)

    def test_full_http_round_reopen_add_round_and_shutdown(self):
        code, state = _http(self.session, 'GET', '/api/state')
        self.assertEqual(code, 200)
        self.assertIsNone(state['notify'])
        self.assertEqual(state['numbers']['Q1'], 1)
        version = state['version']
        # Unchanged poll returns lightweight marker.
        code, same = _http(self.session, 'GET', f'/api/state?since={version}')
        self.assertEqual(code, 200)
        self.assertEqual(same, {'unchanged': True, 'version': version})
        # Catalog endpoint returns structured payload.
        code, cat = _http(self.session, 'GET', '/api/catalog')
        self.assertEqual(code, 200)
        self.assertIn('harnesses', cat)
        # Draft + answer validation.
        code, _ = _http(self.session, 'POST', '/api/draft', {'question_id': 'Q1', 'text': 'черновик'})
        self.assertEqual(code, 200)
        code, err = _http(self.session, 'POST', '/api/answer',
                          {'question_id': 'Q1', 'selected': [], 'text': '   ', 'confirmed': True})
        self.assertEqual(code, 400)
        self.assertIn('Empty answer', err['error'])
        for q in state['rounds'][0]['questions']:
            opt = [q['options'][0]['id']] if q.get('options') else []
            code, _ = _http(self.session, 'POST', '/api/answer',
                            {'question_id': q['id'], 'selected': opt, 'text': 'ok', 'confirmed': True})
            self.assertEqual(code, 200)
        # Submit without notifier returns status='none' immediately.
        code, sub = _http(self.session, 'POST', '/api/submit', {})
        self.assertEqual(code, 200)
        self.assertEqual(sub['round_id'], state['rounds'][0]['id'])
        self.assertTrue(Path(sub['file']).is_file())
        self.assertEqual(sub['notify']['status'], 'none')
        # Reopen request and reopen-only submission.
        code, _ = _http(self.session, 'POST', '/api/reopen', {'question_id': 'Q1', 'reason': 'Новые вводные'})
        self.assertEqual(code, 200)
        code, err = _http(self.session, 'POST', '/api/shutdown', {})
        self.assertEqual(code, 400)
        self.assertIn('Reopen requests', err['error'])
        code, sub2 = _http(self.session, 'POST', '/api/submit', {})
        self.assertEqual(code, 200)
        self.assertIsNone(sub2['round_id'])
        self.assertEqual(sub2['reopen'][0]['question_id'], 'Q1')
        # Add round 2 via HTTP, verify global numbering and notify reset.
        r2 = test_grill_ui.next_round()
        code, _ = _http(self.session, 'POST', '/api/round', {'round': r2})
        self.assertEqual(code, 200)
        code, state2 = _http(self.session, 'GET', '/api/state')
        self.assertEqual(len(state2['rounds']), 2)
        self.assertIsNone(state2['notify'])
        self.assertEqual(state2['numbers']['Q4'], 4)
        for q in r2['questions']:
            code, _ = _http(self.session, 'POST', '/api/answer',
                            {'question_id': q['id'], 'selected': [], 'text': 'r2', 'confirmed': True})
            self.assertEqual(code, 200)
        code, _ = _http(self.session, 'POST', '/api/submit', {})
        self.assertEqual(code, 200)
        # Shutdown finishes the grill and stops the server.
        code, done = _http(self.session, 'POST', '/api/shutdown', {})
        self.assertEqual(code, 200)
        self.assertTrue(done['ok'])
        self.assertEqual(self.proc.wait(timeout=5), 0)
        self.assertTrue(g.read(self.session / 'status.json')['finished'])


class ServerNotifyTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_grill_ui.RoundTests()
        self.fixture.setUp()
        self.store = self.fixture.store

    def tearDown(self):
        self.fixture.tearDown()

    def test_store_submit_delivers_async_and_tracks_sent_and_failed(self):
        # Success path via injected notifier.
        gate = threading.Event()
        seen = []
        def ok_notifier(session, payload):
            gate.wait(2)
            seen.append((session, payload['file'], payload['round_id']))
            return True
        self.store.notifier = ok_notifier
        test_grill_ui.answer_all(self.store)
        result = self.store.submit()
        self.assertEqual(result['notify']['status'], 'pending')
        self.assertEqual(self.store.snapshot()['notify']['status'], 'pending')
        gate.set()
        self.store.wait_notify()
        snap = self.store.snapshot()
        self.assertEqual(snap['notify']['status'], 'sent')
        self.assertIn(result['file'], snap['notify']['message'])
        self.assertEqual(seen, [(self.fixture.root.resolve(), result['file'], result['round_id'])])

        # Failure path surfaces error without failing the submission itself.
        self.store.add_round(test_grill_ui.next_round())
        self.assertIsNone(self.store.snapshot()['notify'])
        def bad_notifier(session, payload):
            raise ValueError('agent terminal gone')
        self.store.notifier = bad_notifier
        test_grill_ui.answer_all(self.store)
        result2 = self.store.submit()
        self.store.wait_notify()
        snap2 = self.store.snapshot()
        self.assertEqual(snap2['notify']['status'], 'failed')
        self.assertIn('agent terminal gone', snap2['notify']['error'])
        self.assertIn('Не удалось написать агенту', snap2['notify']['message'])
        self.assertTrue(Path(result2['file']).is_file())

    def test_notify_json_takes_precedence_and_none_disables_delivery(self):
        g.write(self.fixture.root / 'herdr.json', {'backend': 'hc', 'parent_terminal': 't1'})
        self.assertTrue(grill_notify.has_target(self.fixture.root))
        g.write(self.fixture.root / 'notify.json', {'backend': 'none'})
        self.assertFalse(grill_notify.has_target(self.fixture.root))
        self.assertFalse(grill_notify.deliver(self.fixture.root))
        g.write(self.fixture.root / 'notify.json', {'backend': 'hc', 'parent_terminal': 't9'})
        self.assertEqual(grill_notify.load_target(self.fixture.root)['parent_terminal'], 't9')


if __name__ == '__main__':
    unittest.main()
