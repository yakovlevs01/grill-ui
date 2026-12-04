#!/usr/bin/env python3
"""Isolated real-core/TUI smoke, no app window or paid agent.

Run with Python 3.11+. Scratch cores/XDG live under /var/tmp and are stopped
in finally. Evidence stays in --output; no existing session data is read.
--remote uses a second scratch core via a local byte transport, not SSH.
"""
import argparse
import copy
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = Path(__file__).resolve().parent.parent
HC = shutil.which('hc')


def read(path):
    return json.loads(Path(path).read_text())


def write(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2))
    Path(path).chmod(0o600)


def eventually(fn, label, timeout=20):
    """Bounded test assertion against our own fixture, never a user session."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(.15)
    raise AssertionError('Timed out: ' + label)


def run(argv, env, check=True):
    proc = subprocess.run([str(a) for a in argv], env=env, text=True,
                          capture_output=True, timeout=100)
    if check and proc.returncode:
        raise RuntimeError(f'{argv!r}: {proc.returncode}\n{proc.stdout}\n{proc.stderr}')
    return proc


def hc(env, *args):
    return json.loads(run([HC, args[0], '--json', *args[1:]], env).stdout)


def rpc(env, method, params):
    # Independent JSON-lines client, not the lifecycle helper under test.
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(10)
        sock.connect(env['HC_SOCKET'])
        sock.sendall((json.dumps({'jsonrpc': '2.0', 'id': 1,
                                 'method': method, 'params': params}) + '\n').encode())
        with sock.makefile('rb') as stream:
            reply = json.loads(stream.readline())
        assert 'error' not in reply, reply
        return reply['result']


def isolated(root):
    root.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('HC_', 'HERDR_', 'GRILL_', 'XDG_', 'CODEX_', 'CLAUDE'))
           and k not in ('DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY')}
    env.update(HC_SESSION='grill-smoke', HC_SOCKET=str(root / 'core.sock'))
    for key in ('RUNTIME_DIR', 'STATE_HOME', 'CONFIG_HOME', 'DATA_HOME', 'CACHE_HOME'):
        path = root / key.lower()
        path.mkdir(mode=0o700)
        env['XDG_' + key] = str(path)
    bindir = root / 'bin'
    bindir.mkdir()
    for name, body in {
        'herdr-app': f'echo called >> {shlex.quote(str(root / "forbidden-app"))}; exit 97\n',
        'codex': 'echo \'{"type":"thread.started","thread_id":"smoke-thread"}\'\n'
                 'echo \'{"type":"item.completed","item":{"type":"agent_message","text":"fixture response"}}\'\n',
        'claude': 'exit 0\n',
    }.items():
        path = bindir / name
        path.write_text('#!/bin/sh\n' + body)
        path.chmod(0o700)
    env['PATH'] = str(bindir) + os.pathsep + env['PATH']
    return env


def receiver(root):
    # Fake interactive agent. OSC status and canonical input exercise hc send.
    import termios
    settings = termios.tcgetattr(0)
    settings[3] &= ~termios.ECHO
    termios.tcsetattr(0, termios.TCSANOW, settings)
    write(root / 'receiver-env.json', {k: v for k, v in os.environ.items() if k.startswith('HC_')})
    print('\033]7501;state=idle\033\\', end='', flush=True)
    for line in sys.stdin:
        with (root / 'notices.txt').open('a') as stream:
            stream.write(line)
        print('RECEIVED ' + line, end='', flush=True)
        print('\033]7501;state=done\033\\', end='', flush=True)


def scenario(base, remote, log):
    from grill_client import Client
    execution = base / 'execution'
    env = isolated(execution)
    client_env = None
    session = execution / 'grill'
    evidence = base / 'evidence'
    evidence.mkdir()
    def record(label, data):
        log.append(label + ': ' + json.dumps(data, ensure_ascii=False))
        print(log[-1], flush=True)
    try:
        hc(env, 'server', 'start')
        agent = hc(env, 'run', '--bg', '--no-parent', '--no-notify',
                   '--label', 'herdr.space=smoke-space', '--label', 'herdr.tab=smoke-parent',
                   '--', sys.executable, __file__, '--receiver', execution)['address']
        hc(env, 'wait', agent, '--timeout', '10')
        receiver_env = read(execution / 'receiver-env.json')
        parent_env = {**env, **receiver_env}
        sentinel = hc(env, 'run', '--bg', '--no-parent', '--no-notify', '--', 'cat')['address']
        if remote:
            client_env = isolated(base / 'client')
            hc(client_env, 'server', 'start')
            transport = base / 'transport'
            # Ignore the appended shell line; connect only to our own execution core.
            transport.write_text('#!/bin/sh\nexec env -i ' + shlex.join(
                [f'{k}={v}' for k, v in env.items()] + [HC, 'connect']) + '\n')
            transport.chmod(0o700)
            hc(client_env, 'machine', 'add', '--via', str(transport), '--name', 'fixture',
               '--session', 'grill-smoke')
            assert hc(client_env, 'get', 'fixture/' + agent)['state'] == 'live'
        def command(script, *args, check=True):
            argv = [sys.executable, ROOT / 'scripts' / script, *args]
            if remote:
                argv = [HC, 'exec', '--on', 'fixture', '--', 'env',
                        *[f'{k}={v}' for k, v in parent_env.items() if k.startswith('HC_')], *argv]
                return run(argv, client_env, check)
            return run(argv, parent_env, check)
        def lifecycle(action, check=True):
            args = ['--focus'] if action == 'open' else []
            return command('grill_herdr.py', action, '--session', session, *args, check=check)
        def round_doc(n):
            return {'id': f'r{n}', 'title': f'Smoke round {n}', 'goal': 'Test fixture', 'context': 'Own smoke fixture',
                    'questions': [{'id': f'Q{n}', 'title': f'Fixture question {n}',
                    'body': 'Choose fixture', 'context': 'Own fixture', 'mode': 'single', 'recommendation': 'Choose yes',
                    'recommended': ['yes'], 'options': [{'id': 'yes', 'label': 'Yes'}]}]}
        round1 = execution / 'round1.json'
        write(round1, round_doc(1))
        command('grill_ui.py', 'init', '--session', session, '--round', round1,
                '--cwd', execution, '--harness', 'codex', '--model', 'smoke', '--effort', 'high')
        opened = json.loads(lifecycle('open').stdout)
        record('open without layout', opened)
        assert opened['tui_started'] and not opened['focused']
        assert not opened['named'] and not opened['tab_registered'] and opened['layout_error']
        terminal = opened['terminal']
        labels = hc(env, 'get', terminal)['labels']
        assert labels['herdr.space'] == 'smoke-space' and labels['herdr.tab'] == opened['tab']
        before = hc(env, 'ls')
        doc = {'version': 1, 'spaces': [{'id': 'smoke-space', 'name': 'Fixture',
               'folder': str(execution), 'active': 'smoke-parent', 'tabs': [
               {'id': 'smoke-parent', 'name': 'Parent', 'root': {'id': 'parent-root', 'type': 'row',
                'children': [{'id': 'parent-pane', 'type': 'block', 'content': {'terminal': agent}}]}}]}],
               'active': 'smoke-space', 'smoke_preserve': {'key': 'untouched'}}
        rpc(env, 'doc.set', {'name': 'herdr-app', 'version': 0, 'value': doc})
        again = json.loads(lifecycle('open').stdout)
        record('repeat open with layout', again)
        assert again['reused'] and again['terminal'] == terminal and again['tab'] == opened['tab']
        assert again['named'] and again['tab_registered'] and not again['focused']
        after_doc = rpc(env, 'doc.get', {'name': 'herdr-app'})['value']
        old_tabs = after_doc['spaces'][0]['tabs']
        assert len(old_tabs) == 2 and old_tabs[1]['name'] == 'Grill'
        normalized = copy.deepcopy(after_doc)
        normalized['spaces'][0]['tabs'].pop()
        assert normalized == doc, 'registration changed unrelated layout or active selection'
        assert len(hc(env, 'ls')['terminals']) == len(before['terminals']), 'duplicate terminal'

        # Force one genuine CAS conflict at doc.set, then let lifecycle retry.
        race_code = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import grill_herdr as h
owner = json.load(open(sys.argv[2]))
env = dict(os.environ)
original = h.hc_rpc
record = original('doc.get', {'name': 'herdr-app'}, env)
record['value']['spaces'][0]['tabs'][1]['name'] = 'Needs rename'
original('doc.set', {'name': 'herdr-app', 'version': record['version'], 'value': record['value']}, env)
raced = []
def conflicting(method, params, env):
    if method == 'doc.set' and not raced:
        raced.append(True)
        record = original('doc.get', {'name': 'herdr-app'}, env)
        record['value']['concurrent_edit'] = 'preserved'
        original('doc.set', {'name': 'herdr-app', 'version': record['version'], 'value': record['value']}, env)
    return original(method, params, env)
h.hc_rpc = conflicting
result = h.hc_name_tab(owner, env)
assert raced and result['named'] and not result['layout_error'], result
assert original('doc.get', {'name': 'herdr-app'}, env)['value']['concurrent_edit'] == 'preserved'
print(json.dumps(result))
"""
        raced = run([sys.executable, '-c', race_code, ROOT / 'scripts', session / 'herdr.json'], parent_env)
        record('CAS conflict retry preserves concurrent edit', json.loads(raced.stdout))

        assert lifecycle('finish', check=False).returncode != 0, 'finish accepted unanswered round'
        api = Client(session)
        for n in (1, 2):
            if n == 2:
                path = execution / 'round2.json'
                write(path, round_doc(n))
                command('grill_ui.py', 'add-round', '--session', session, '--round', path)
                reopened = json.loads(lifecycle('open').stdout)
                assert reopened['reused'] and reopened['terminal'] == terminal
            # Real keys: select, confirm, and submit using the running TUI.
            eventually(lambda: f'Smoke round {n}' in run([HC, 'read', '--lines', '0', terminal], env).stdout,
                       'TUI shows round')
            hc(env, 'keys', terminal, 'enter')
            eventually(lambda: read(session / 'state.json')['answers'][f'Q{n}']['selected'] == ['yes'], 'choice selected')
            hc(env, 'keys', terminal, 'enter')
            eventually(lambda: read(session / 'status.json')['confirmed'] == 1, 'answer confirmed')
            hc(env, 'keys', terminal, 'enter')
            status = eventually(lambda: (s if s['submitted'] else None)
                                if (s := read(session / 'status.json')) else None, 'TUI submit')
            result = read(status['result_file'])
            assert result['round_id'] == f'r{n}'
            assert len(result['answers']) == 1
            notice = eventually(lambda: (execution / 'notices.txt').read_text()
                                if (execution / 'notices.txt').exists()
                                and status['result_file'] in (execution / 'notices.txt').read_text() else None,
                                'hc send delivered result path')
            assert notice.count(status['result_file']) == 1
            screen = eventually(lambda: text if 'Новые вопросы появятся здесь сами.' in (text := run([HC, 'read', '--lines', '0', terminal], env).stdout) else None, 'TUI waiting screen')
            (evidence / f'round{n}-screen.txt').write_text(screen)
            assert hc(env, 'get', terminal)['state'] == 'live'
            record(f'round {n} result/notice', {'status': status, 'result': result, 'notice': notice})
        assert not (execution / 'forbidden-app').exists(), 'herdr-app was called'
        # A changed ownership label must refuse closure, including HTTP shutdown.
        hc(env, 'label', terminal, 'herdr.tab=foreign-tab')
        refused = lifecycle('finish', check=False)
        assert refused.returncode != 0 and 'refusing' in refused.stderr
        assert api.healthy() and hc(env, 'get', terminal)['state'] == 'live'
        hc(env, 'label', terminal, 'herdr.tab=' + opened['tab'])
        # A foreign pane placed beside Grill must survive shared-document cleanup.
        if remote:
            mixed = rpc(env, 'doc.get', {'name': 'herdr-app'})
            mixed['value']['spaces'][0]['tabs'][1]['root']['children'].append(
                {'id': 'foreign-pane', 'type': 'block', 'content': {'terminal': sentinel}})
            rpc(env, 'doc.set', {'name': 'herdr-app', 'version': mixed['version'], 'value': mixed['value']})
        finished = json.loads(lifecycle('finish').stdout)
        record('finish', finished)
        assert finished['finished']
        eventually(lambda: not api.healthy(), 'grill HTTP server stopped')
        live = hc(env, 'ls')['terminals']
        addresses = {t['address'] for t in live}
        assert terminal not in addresses and {agent, sentinel} <= addresses
        assert not (session / 'server.json').exists() or not api.healthy()
        assert json.loads(lifecycle('finish').stdout)['already_finished']
        assert lifecycle('open', check=False).returncode != 0
        final_doc = rpc(env, 'doc.get', {'name': 'herdr-app'})['value']
        write(evidence / 'layout-after-finish.json', final_doc)
        record('metadata after finish', final_doc)
        assert final_doc['spaces'][0]['tabs'][0] == doc['spaces'][0]['tabs'][0]
        if remote:
            assert final_doc['spaces'][0]['tabs'][1]['root']['children'] == [
                {'id': 'foreign-pane', 'type': 'block', 'content': {'terminal': sentinel}}]
        else:
            assert len(final_doc['spaces'][0]['tabs']) == 1, 'empty Grill tab remains'
        assert final_doc['concurrent_edit'] == 'preserved'
        assert final_doc['active'] == doc['active']
        assert final_doc['spaces'][0]['active'] == doc['spaces'][0]['active']
        write(evidence / 'layout.json', after_doc)
        record('PASS', {'mode': 'remote-loopback' if remote else 'local', 'survivors': sorted(addresses),
                        'evidence': str(evidence), 'app_calls': 0})
    finally:
        if 'terminal' in locals():
            (evidence / 'last-screen.txt').write_text(run([HC, 'read', '--lines', '0', terminal], env, check=False).stdout)
        if (session / 'server.json').exists():
            try:
                Client(session).request('/api/shutdown', {})
            except (OSError, ValueError):
                pass
        if client_env:
            run([HC, 'server', 'stop'], client_env, check=False)
        run([HC, 'server', 'stop'], env, check=False)


def mod_scenario(base, remote, log):
    """Real-core end-to-end smoke for `--ui herdr-mod` and server-side hc send."""
    from grill_client import Client
    execution = base / 'execution'
    env = isolated(execution)
    client_env = None
    session = execution / 'grill-mod'
    evidence = base / 'evidence'
    evidence.mkdir()

    def record(label, data):
        log.append(f'[herdr-mod] {label}: ' + json.dumps(data, ensure_ascii=False))
        print(log[-1], flush=True)

    try:
        hc(env, 'server', 'start')
        agent = hc(env, 'run', '--bg', '--no-parent', '--no-notify',
                   '--label', 'herdr.space=smoke-space', '--label', 'herdr.tab=smoke-parent',
                   '--', sys.executable, __file__, '--receiver', execution)['address']
        hc(env, 'wait', agent, '--timeout', '10')
        receiver_env = read(execution / 'receiver-env.json')
        parent_env = {**env, **receiver_env}
        sentinel = hc(env, 'run', '--bg', '--no-parent', '--no-notify', '--', 'cat')['address']
        doc = {'version': 1, 'spaces': [{'id': 'smoke-space', 'name': 'Fixture',
               'folder': str(execution), 'active': 'smoke-parent', 'tabs': [
               {'id': 'smoke-parent', 'name': 'Parent', 'root': {'id': 'parent-root', 'type': 'row',
                'children': [{'id': 'parent-pane', 'type': 'block', 'content': {'terminal': agent}}]}}]}],
               'active': 'smoke-space', 'smoke_preserve': {'key': 'untouched'}}
        rpc(env, 'doc.set', {'name': 'herdr-app', 'version': 0, 'value': doc})
        if remote:
            client_env = isolated(base / 'client')
            hc(client_env, 'server', 'start')
            transport = base / 'transport'
            transport.write_text('#!/bin/sh\nexec env -i ' + shlex.join(
                [f'{k}={v}' for k, v in env.items()] + [HC, 'connect']) + '\n')
            transport.chmod(0o700)
            hc(client_env, 'machine', 'add', '--via', str(transport), '--name', 'fixture',
               '--session', 'grill-smoke')
            assert hc(client_env, 'get', 'fixture/' + agent)['state'] == 'live'

        def command(*args, check=True):
            argv = [sys.executable, ROOT / 'scripts' / 'grill.py', *args]
            if remote:
                argv = [HC, 'exec', '--on', 'fixture', '--', 'env',
                        *[f'{k}={v}' for k, v in parent_env.items() if k.startswith('HC_')], *argv]
                return run(argv, client_env, check)
            return run(argv, parent_env, check)

        def round_doc(n):
            return {'id': f'r{n}', 'title': f'Mod round {n}', 'goal': 'Mod smoke', 'context': 'Own smoke fixture',
                    'questions': [{'id': f'MQ{n}', 'title': f'Mod question {n}',
                    'body': 'Choose fixture', 'context': 'Own fixture', 'mode': 'single', 'recommendation': 'Choose yes',
                    'recommended': ['yes'], 'options': [{'id': 'yes', 'label': 'Yes'}]}]}

        round1 = execution / 'round1.json'
        write(round1, round_doc(1))
        command('init', '--session', session, '--round', round1,
                '--cwd', execution, '--harness', 'codex', '--model', 'smoke', '--effort', 'high')
        before_terms = len(hc(env, 'ls')['terminals'])
        opened = json.loads(command('open', '--session', session, '--ui', 'herdr-mod').stdout)
        record('open', opened)
        assert opened['frontend'] == 'herdr-mod' and opened['place'] == 'pane'
        assert not opened['reused'] and not opened['focused']
        assert opened['tab_registered'] and opened['named'] and not opened['layout_error']
        assert len(hc(env, 'ls')['terminals']) == before_terms, 'herdr-mod should not spawn a terminal'
        after_doc = rpc(env, 'doc.get', {'name': 'herdr-app'})['value']
        assert len(after_doc['spaces'][0]['tabs']) == 1
        parent_children = after_doc['spaces'][0]['tabs'][0]['root']['children']
        assert len(parent_children) == 2 and parent_children[0]['content'] == {'terminal': agent}
        assert parent_children[1]['content'] == {
            'mod': 'grill-ui', 'props': {'session': str(session.resolve()), 'host': socket.gethostname()},
        }
        again = json.loads(command('open', '--session', session, '--ui', 'herdr-mod').stdout)
        assert again['reused'] and again['pane'] == opened['pane']

        api = Client(session)
        assert api.healthy()
        for n in (1, 2):
            if n == 2:
                r2 = execution / 'round2.json'
                write(r2, round_doc(2))
                command('add-round', '--session', session, '--round', r2)
                reopened = json.loads(command('open', '--session', session).stdout)
                assert reopened['reused'] and reopened['frontend'] == 'herdr-mod'
            api.request('/api/answer', {'question_id': f'MQ{n}', 'selected': ['yes'], 'text': '', 'confirmed': True})
            sub = api.request('/api/submit', {})
            assert sub['round_id'] == f'r{n}'
            # Server-side hc send wakes the receiver agent even without any TUI running.
            notice = eventually(lambda: (execution / 'notices.txt').read_text()
                                if (execution / 'notices.txt').exists()
                                and sub['file'] in (execution / 'notices.txt').read_text() else None,
                                f'server-side hc send for mod round {n}')
            assert notice.count(sub['file']) == 1
            snap = eventually(lambda: st if (st := api.request('/api/state')).get('notify', {}).get('status') == 'sent' else None,
                              f'notify status sent for round {n}')
            record(f'round {n} submit/notify', {'file': sub['file'], 'notify': snap['notify']})

        assert not (execution / 'forbidden-app').exists(), 'herdr-app CLI was called'
        if remote:
            mixed = rpc(env, 'doc.get', {'name': 'herdr-app'})
            mixed['value']['spaces'][0]['tabs'][0]['root']['children'].append(
                {'id': 'foreign-pane', 'type': 'block', 'content': {'terminal': sentinel}})
            rpc(env, 'doc.set', {'name': 'herdr-app', 'version': mixed['version'], 'value': mixed['value']})
        finished = json.loads(command('finish', '--session', session).stdout)
        record('finish', finished)
        assert finished['finished'] and finished['frontend'] == 'herdr-mod' and not finished['layout_error']
        eventually(lambda: not api.healthy(), 'mod server stopped')
        final_doc = rpc(env, 'doc.get', {'name': 'herdr-app'})['value']
        if remote:
            assert final_doc['spaces'][0]['tabs'][0]['root']['children'] == [
                {'id': 'parent-pane', 'type': 'block', 'content': {'terminal': agent}},
                {'id': 'foreign-pane', 'type': 'block', 'content': {'terminal': sentinel}},
            ]
        else:
            assert final_doc['spaces'][0]['tabs'][0] == doc['spaces'][0]['tabs'][0]
        assert final_doc['active'] == doc['active']
        assert final_doc['spaces'][0]['active'] == doc['spaces'][0]['active']
        record('PASS', {'mode': 'remote-loopback' if remote else 'local', 'app_calls': 0})
    finally:
        if (session / 'server.json').exists():
            try:
                Client(session).request('/api/shutdown', {})
            except (OSError, ValueError):
                pass
        if client_env:
            run([HC, 'server', 'stop'], client_env, check=False)
        run([HC, 'server', 'stop'], env, check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receiver', type=Path)
    parser.add_argument('--remote', action='store_true')
    parser.add_argument('--output', type=Path, default=Path('/tmp/grill-e2e-report.txt'))
    args = parser.parse_args()
    if args.receiver:
        receiver(args.receiver)
        return
    base = Path(tempfile.mkdtemp(prefix='grill-hc-', dir='/var/tmp'))
    log = ['Scratch: ' + str(base), 'No real app/window/LLM; remote is a second local core over --via.']
    code = 0
    try:
        local = base / 'local'
        local.mkdir()
        scenario(local, False, log)
        local_mod = base / 'local-mod'
        local_mod.mkdir()
        mod_scenario(local_mod, False, log)
        if args.remote:
            remote = base / 'remote'
            remote.mkdir()
            scenario(remote, True, log)
            remote_mod = base / 'remote-mod'
            remote_mod.mkdir()
            mod_scenario(remote_mod, True, log)
    except Exception:
        log.append(traceback.format_exc())
        code = 1
    finally:
        args.output.write_text('\n\n'.join(log) + '\n')
        print(f'Report: {args.output}', flush=True)
    sys.exit(code)


if __name__ == '__main__':
    main()
