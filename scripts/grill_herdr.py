#!/usr/bin/env python3
"""Install, open, wait for and finish the Grill tab of one grill on the agent's Herdr server.

Two backends: the Herdr app, whose terminals run in herdr-core (`hc`, HC_TERMINAL_ID), and the
older Herdr multiplexer (`herdr`, HERDR_ENV=1). herdr.json records which one owns the grill."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import secrets
import select
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from grill_client import Client
from grill_ui import load_state, offline, read, require, summary, write

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share'))) / 'grill-ui'
PYTHON = DATA / 'venv/bin/python'
# Digest of the requirements.txt this venv was built from; written only after a full install.
STAMP = DATA / 'venv/grill-requirements.sha256'
CONTEXT_KEYS = ('HERDR_SOCKET_PATH', 'HERDR_SESSION', 'HERDR_CONFIG_PATH',
                'HERDR_BIN_PATH', 'HERDR_WORKSPACE_ID', 'HERDR_TAB_ID', 'HERDR_PANE_ID')
SUBMIT_NOTICE = 'Готово: ответы Grill отправлены'
REOPEN_NOTICE = 'Готово: запрос на пересмотр Grill отправлен'
TUI_START = 20


def is_hc(owner):
    return owner.get('backend') == 'hc'


def tui_command(session):
    return [str(PYTHON), str(ROOT / 'scripts/grill_tui.py'), '--session', str(session)]


def runs_this_tui(argv, session):
    return str(ROOT / 'scripts/grill_tui.py') in argv and str(session) in argv


# --- Herdr app: terminals live in herdr-core; the window adopts them by their labels. ---

def hc(args, env=None):
    env = dict(os.environ if env is None else env)
    binary = env.get('GRILL_HC') or shutil.which('hc', path=env.get('PATH')) \
        or shutil.which('hc', path=str(Path.home() / '.local/bin'))
    require(binary, 'hc (herdr-core) is not installed')
    # --json goes before any `--`: after it, it would become the program's argument.
    result = subprocess.run([binary, args[0], '--json', *args[1:]], env=env, capture_output=True, text=True, timeout=30)
    try:
        data = json.loads(result.stdout or result.stderr)
    except json.JSONDecodeError:
        data = {'error': {'message': result.stderr.strip() or result.stdout.strip() or 'hc failed'}}
    if result.returncode != 0 or (isinstance(data, dict) and 'error' in data):
        error = data.get('error') if isinstance(data, dict) else None
        message = error.get('message') if isinstance(error, dict) else error
        raise ValueError(f'hc {args[0]}: {message or "failed"}')
    return data


def hc_terminal(address, env):
    """The terminal, or None once it is gone or finished."""
    try:
        info = hc(['get', address], env)
    except ValueError as exc:
        if 'no terminal' in str(exc):
            return None
        raise
    return info if info.get('state') == 'live' else None


def hc_rpc(method, params, env):
    """The document API has no CLI verb. Use hc's supported JSON-RPC transport."""
    binary = env.get('GRILL_HC') or shutil.which('hc', path=env.get('PATH'))
    require(binary, 'hc (herdr-core) is not installed')
    with subprocess.Popen([binary, 'connect'], env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as proc:
        try:
            proc.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}) + '\n')
            proc.stdin.flush()
            require(select.select([proc.stdout], [], [], 15)[0], 'core document request timed out')
            reply = json.loads(proc.stdout.readline())
            if 'error' in reply:
                error = reply['error']
                raise ValueError(f'{method}: {error.get("data", {}).get("kind", "error")}: {error.get("message")}')
            return reply['result']
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def hc_name_tab(owner, env):
    """Register/name our tab in the execution core's shared layout, never a client's view.

    CAS preserves concurrent client edits. All IDs here are core-local; the app
    adds its own connection prefix when it reads this machine's document.
    """
    result = {'tab_registered': False, 'named': False, 'layout_error': None}
    try:
        for _ in range(8):
            record = hc_rpc('doc.get', {'name': 'herdr-app'}, env)
            doc = record['value']
            require(isinstance(doc, dict) and isinstance(doc.get('spaces'), list),
                    'The core has no herdr-app layout document yet')
            spaces = [s for s in doc['spaces'] if s.get('id') == owner['workspace']]
            require(len(spaces) == 1, 'Agent space is missing or ambiguous in the shared layout')
            space = spaces[0]
            tabs = [t for s in doc['spaces'] for t in s.get('tabs', []) if t.get('id') == owner['tab']]
            require(len(tabs) <= 1, 'Grill tab ID is ambiguous in the shared layout')
            if tabs:
                tab = tabs[0]
                require(tab in space['tabs'], 'Grill tab moved to another space')
                def terminals(node):
                    found = [node['content']['terminal']] if 'terminal' in node.get('content', {}) else []
                    return found + [t for c in node.get('children', []) for t in terminals(c)]
                require(owner['terminal'] in terminals(tab['root']), 'Grill tab contains a different terminal')
                result['tab_registered'] = True
                if tab.get('name') == 'Grill':
                    result['named'] = True
                    return result
                tab['name'] = 'Grill'
            else:
                space.setdefault('tabs', []).append({
                    'id': owner['tab'], 'name': 'Grill',
                    'root': {'id': owner['tab'], 'type': 'row', 'children': [
                        {'id': 'p' + secrets.token_hex(16), 'type': 'block',
                         'content': {'terminal': owner['terminal']}}]}})
            try:
                hc_rpc('doc.set', {'name': 'herdr-app', 'version': record['version'], 'value': doc}, env)
                # Reread to confirm and to retry if a concurrent client changed the name.
            except ValueError as exc:
                if ': conflict:' not in str(exc):
                    raise
        raise ValueError('Shared layout kept changing; retry open to register the Grill name')
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        result['layout_error'] = str(exc)
    return result


def hc_forget_tab(owner, env):
    """Remove only our terminal's layout nodes; preserve anything the user added."""
    def prune(node):
        if node.get('content', {}).get('terminal') == owner['terminal']:
            require(not node.get('floating'), 'Grill pane has floating user content; leaving its layout intact')
            return None, True
        changed = False
        if 'children' in node:
            children = []
            for child in node['children']:
                kept, removed = prune(child)
                changed |= removed
                if kept is not None:
                    children.append(kept)
            node['children'] = children
            if changed and not children and not node.get('floating'):
                return None, True
        return node, changed
    try:
        for _ in range(8):
            record = hc_rpc('doc.get', {'name': 'herdr-app'}, env)
            doc = record['value']
            if doc is None:
                return None
            spaces = [s for s in doc['spaces'] if s.get('id') == owner['workspace']]
            require(len(spaces) <= 1, 'Agent space is ambiguous in the shared layout')
            if not spaces:
                return None
            tabs = spaces[0]['tabs']
            matches = [t for t in tabs if t.get('id') == owner.get('tab')]
            require(len(matches) <= 1, 'Grill tab ID is ambiguous in the shared layout')
            if not matches:
                return None
            tab = matches[0]
            root, changed = prune(tab['root'])
            if not changed:
                return None
            if root is None:
                if tab.get('floating'):
                    tab['root'] = {'id': tab['root'].get('id', owner['tab']), 'type': 'row', 'children': []}
                else:
                    tabs.remove(tab)
            else:
                tab['root'] = root
            try:
                hc_rpc('doc.set', {'name': 'herdr-app', 'version': record['version'], 'value': doc}, env)
                return None
            except ValueError as exc:
                if ': conflict:' not in str(exc):
                    raise
        raise ValueError('Shared layout kept changing; Grill terminal stopped but layout cleanup needs retry')
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        return str(exc)


def hc_context():
    address = os.environ['HC_TERMINAL_ID']
    me = hc(['get', address])
    labels = me.get('labels', {})
    require(labels.get('herdr.space') and labels.get('herdr.tab'),
            'This terminal is not in a Herdr app space; run the agent in a Herdr tab')
    endpoint = os.environ.get('HC_TERMINAL_SOCKET')
    return {'backend': 'hc', 'host': socket.gethostname(),
            'socket': str(Path(endpoint).resolve()) if endpoint else 'hc',
            'env': {k: os.environ[k] for k in ('HC_TERMINAL_SOCKET',) if k in os.environ},
            'hc': shutil.which('hc') or '', 'workspace': labels['herdr.space'],
            'parent_tab': labels['herdr.tab'], 'parent_terminal': address,
            'parent_created': me['created_ms']}


def hc_env(owner):
    require(owner['host'] == socket.gethostname(), 'This round belongs to another host')
    # The TUI's own terminal sets HC_TERMINAL_ID; hc then signs messages as the Grill tab.
    env = dict(os.environ)
    env.update(owner['env'])
    if owner.get('hc'):
        env['GRILL_HC'] = owner['hc']
    return env


def hc_owned(owner, env):
    """The live Grill terminal. Its tab label is a random ID only this grill wrote, so a reused
    address cannot pass; a core restart keeps the address and labels and puts a shell in place."""
    if not owner.get('terminal'):
        return None
    info = hc_terminal(owner['terminal'], env)
    if not info:
        return None
    require(info.get('labels', {}).get('herdr.tab') == owner.get('tab'),
            'Grill terminal changed; refusing to close or replace it')
    return info


def hc_idle(info):
    """A core restart replaces the lost TUI with a shell in place; nothing else may run there."""
    foreground = info.get('foreground') or {}
    return foreground.get('pid') in (None, info.get('pid'))


def hc_drop(owner, env):
    address = owner['terminal']
    hc(['kill', address], env)
    for _ in range(50):
        if not hc_terminal(address, env):
            break
        time.sleep(.1)
    with contextlib.suppress(ValueError):
        hc(['rm', address], env)


def hc_start(owner, env, session, cwd):
    """Run the TUI as the program of a new terminal labelled for a new tab of the agent's space."""
    owner['tab'] = 'tb' + secrets.token_hex(16)
    created = hc(['run', '--bg', '--no-parent', '--no-notify', '--cwd', cwd,
                  '--label', 'herdr.space=' + owner['workspace'], '--label', 'herdr.tab=' + owner['tab'],
                  '--', *tui_command(session)], env)
    owner['terminal'] = created['address']
    write(session / 'herdr.json', owner)
    deadline = time.monotonic() + TUI_START
    while time.monotonic() < deadline:
        if tui_alive(session):
            return
        if not hc_terminal(owner['terminal'], env):
            raise ValueError(f'Grill TUI exited at start; inspect `hc read {owner["terminal"]}`')
        time.sleep(.25)
    hc_drop(owner, env)
    raise ValueError('Grill TUI did not start within 20 seconds')


def hc_open(args, session, caller):
    path = session / 'herdr.json'
    owner = read(path) if path.exists() else caller
    require(is_hc(owner) and owner['host'] == caller['host'] and owner['socket'] == caller['socket']
            and owner['workspace'] == caller['workspace'],
            'Grill belongs to a different Herdr server/space')
    require(not owner.get('finished'), 'This grill is finished; start a new one')
    env = hc_env(owner)
    ensure_server(session)
    info = hc_owned(owner, env)
    if info and not tui_alive(session):
        require(hc_idle(info), 'Grill tab contains another foreground process; refusing to replace it')
        hc_drop(owner, env)
        info = None
    reused = bool(info)
    if not reused:
        if owner.get('terminal'):
            # The owner closed the tab: its finished terminal is no longer needed.
            with contextlib.suppress(ValueError):
                hc(['rm', owner['terminal']], env)
            cleanup_error = hc_forget_tab(owner, env)
            require(not cleanup_error, cleanup_error or '')
        hc_start(owner, env, session, read(session / 'state.json')['cwd'])
    layout = hc_name_tab(owner, env)
    registry = DATA / 'active' / (registry_key(owner) + '.json')
    write(registry, {'session': str(session)})
    print(json.dumps({'tab': owner['tab'], 'terminal': owner['terminal'], 'workspace': owner['workspace'],
                      'host': owner['host'], 'session': str(session), 'reused': reused,
                      'tui_started': tui_alive(session), 'focused': False,
                      **layout}, ensure_ascii=False))


def hc_close(owner, session):
    env = hc_env(owner)
    info = hc_owned(owner, env)
    if info:
        require(tui_alive(session) or hc_idle(info), 'Another process occupies the Grill tab; refusing to close it')
        hc_drop(owner, env)
    elif owner.get('terminal'):
        with contextlib.suppress(ValueError):
            hc(['rm', owner['terminal']], env)
    return hc_forget_tab(owner, env)


def hc_agent(owner):
    env = hc_env(owner)
    info = hc_terminal(owner['parent_terminal'], env)
    require(info and info.get('created_ms') == owner['parent_created'], 'Original agent terminal is gone')
    return info, env


def herdr_binary(env):
    # A rebuilt Herdr leaves the server with a stale "/path/herdr (deleted)".
    binary = env.get('HERDR_BIN_PATH')
    if binary and os.access(binary, os.X_OK):
        return binary
    return shutil.which('herdr', path=env.get('PATH'))


def herdr(args, env=None):
    env = dict(os.environ if env is None else env)
    binary = herdr_binary(env)
    require(binary, 'herdr is not installed')
    result = subprocess.run([binary, *args], env=env, capture_output=True, text=True, timeout=15)
    require(result.returncode == 0, result.stderr.strip() or result.stdout.strip() or 'Herdr command failed')
    try:
        return json.loads(result.stdout)['result']
    except json.JSONDecodeError:
        return {'text': result.stdout}


def context():
    # An old Herdr started inside a Herdr app terminal passes HC_TERMINAL_ID to its panes:
    # HERDR_ENV marks the innermost multiplexer.
    if os.environ.get('HERDR_ENV') != '1' and os.environ.get('HC_TERMINAL_ID'):
        return hc_context()
    require(os.environ.get('HERDR_ENV') == '1', 'Run inside the agent’s Herdr pane')
    require(os.environ.get('HERDR_SOCKET_PATH'), 'Missing Herdr server socket')
    pane = herdr(['pane', 'current', '--current'])['pane']
    endpoint = Path(os.environ['HERDR_SOCKET_PATH']).resolve()
    stat = endpoint.stat()
    # Live handoff keeps pane processes, so the shell PID outlives terminal IDs.
    shell = herdr(['pane', 'process-info', '--pane', pane['pane_id']])['process_info'].get('shell_pid')
    return {'host': socket.gethostname(), 'socket': str(endpoint),
            'socket_identity': [stat.st_dev, stat.st_ino],
            'env': {k: os.environ[k] for k in CONTEXT_KEYS if k in os.environ},
            'workspace': pane['workspace_id'], 'parent_tab': pane['tab_id'],
            'parent_pane': pane['pane_id'], 'parent_terminal': pane['terminal_id'],
            'parent_shell': shell}


def owner_env(owner, session=None):
    require(owner['host'] == socket.gethostname(), 'This round belongs to another host')
    env = {k: v for k, v in os.environ.items() if not k.startswith('HERDR_')}
    env.update(owner['env'])
    env.update(HERDR_ENV='1', HERDR_SOCKET_PATH=owner['socket'])
    stat = Path(owner['socket']).stat()
    if owner['socket_identity'] != [stat.st_dev, stat.st_ino]:
        # A restart kills the TUI; a live handoff keeps it and changes only the socket and terminal IDs.
        require(session and tui_alive(session), 'Herdr server endpoint changed; refusing to reuse old tab IDs')
        rebind(session, owner, env, [stat.st_dev, stat.st_ino])
    return env


def tui_alive(session):
    # grill_tui.py holds this lock while it runs, even when the caller is that TUI.
    with (Path(session) / 'tui.lock').open('a') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def runs_tui(info, session):
    return any(runs_this_tui(p.get('argv', []), session) for p in info.get('foreground_processes', []))


def rebind(session, owner, env, identity):
    """Adopt a live handoff: the recorded panes survive, their terminal IDs are new."""
    session = Path(session).resolve()
    changed = 'Herdr server endpoint changed and '
    panes = herdr(['pane', 'list', '--workspace', owner['workspace']], env)['panes']
    panes = [p for p in panes if p['tab_id'] == owner.get('tab')]
    require(len(panes) == 1 and panes[0]['pane_id'] == owner['pane'],
            changed + 'the Grill tab topology differs; refusing to reuse old tab IDs')
    info = herdr(['pane', 'process-info', '--pane', owner['pane']], env)['process_info']
    require(runs_tui(info, session), changed + 'the Grill tab does not run this round; refusing to reuse old tab IDs')
    parent = herdr(['pane', 'get', owner['parent_pane']], env)['pane']
    require(parent['workspace_id'] == owner['workspace'],
            changed + 'the agent pane moved; refusing to reuse old tab IDs')
    # Rounds opened before parent_shell was recorded rely on the pane ID alone.
    if owner.get('parent_shell'):
        info = herdr(['pane', 'process-info', '--pane', owner['parent_pane']], env)['process_info']
        require(info.get('shell_pid') == owner['parent_shell'],
                changed + 'the agent pane has a new shell; refusing to reuse old tab IDs')
    owner.update(socket_identity=identity, terminal=panes[0]['terminal_id'],
                 parent_terminal=parent['terminal_id'])
    write(session / 'herdr.json', owner)


@contextmanager
def locked(session):
    with (session / 'lifecycle.lock').open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def ensure_server(session):
    client = Client(session)
    if client.healthy():
        return client
    with (session / 'server.log').open('ab') as log:
        proc = subprocess.Popen([str(PYTHON), str(ROOT / 'scripts/grill_ui.py'),
            'serve', '--session', str(session)], stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, start_new_session=True)
    for _ in range(60):
        if client.healthy():
            return client
        if proc.poll() is not None:
            raise ValueError(f'Server failed; inspect {session / "server.log"}')
        time.sleep(.1)
    raise ValueError(f'Server startup timed out; inspect {session / "server.log"}')


def registry_key(owner):
    return hashlib.sha256((owner['socket'] + ':' + owner['workspace']).encode()).hexdigest()[:24]


def tab_present(owner, env):
    return any(t['tab_id'] == owner.get('tab') for t in
               herdr(['tab', 'list', '--workspace', owner['workspace']], env)['tabs'])


def owned_pane(owner, env):
    panes = herdr(['pane', 'list', '--workspace', owner['workspace']], env)['panes']
    panes = [p for p in panes if p['tab_id'] == owner['tab']]
    require(len(panes) == 1 and panes[0]['pane_id'] == owner['pane']
            and panes[0]['terminal_id'] == owner['terminal'],
            'Grill tab topology changed; refusing to close or replace user panes')
    return panes[0]


def run_tui(owner, env, session):
    """Type the TUI command into the Grill pane and wait until the TUI holds its lock."""
    command = shlex.join(tui_command(session))
    herdr(['pane', 'run', owner['pane'], command], env)
    retried = False
    deadline = time.monotonic() + TUI_START
    while time.monotonic() < deadline:
        time.sleep(.25)
        if tui_alive(session):
            return
        info = herdr(['pane', 'process-info', '--pane', owner['pane']], env)['process_info']
        idle = info['foreground_process_group_id'] == info['shell_pid']
        # A new pane's shell may drop an Enter typed before its first prompt; the
        # command then sits unexecuted. Enter again only while nothing runs there.
        if idle and not retried and time.monotonic() > deadline - 17:
            herdr(['pane', 'send-keys', owner['pane'], 'enter'], env)
            retried = True
    raise ValueError('Grill TUI did not start; look at the Grill tab')


def open_tab(args):
    session = Path(args.session).resolve()
    require((session / 'state.json').is_file(), 'Initialize the grill first')
    ensure_venv()
    # Fail before opening a tab if the environment is incomplete.
    subprocess.run([str(PYTHON), '-c', 'import textual'], check=True, capture_output=True)
    caller = context()
    with locked(session):
        if is_hc(caller):
            hc_open(args, session, caller)
            return
        path = session / 'herdr.json'
        owner = read(path) if path.exists() else caller
        require(owner['host'] == caller['host'] and owner['socket'] == caller['socket']
                and owner['workspace'] == caller['workspace'],
                'Grill belongs to a different Herdr server/workspace')
        require(not owner.get('finished'), 'This grill is finished; start a new one')
        env = owner_env(owner, session)
        ensure_server(session)
        if owner.get('tab') and tab_present(owner, env):
            owned_pane(owner, env)
            with (session / 'tui.lock').open('a') as tui_lock:
                try:
                    fcntl.flock(tui_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    info = herdr(['pane', 'process-info', '--pane', owner['pane']], env)['process_info']
                    require(info['foreground_process_group_id'] == info['shell_pid'],
                            'Grill tab contains another foreground process; refusing to type into it')
                    fcntl.flock(tui_lock, fcntl.LOCK_UN)
                    run_tui(owner, env, session)
            print(json.dumps({'tab': owner['tab'], 'reused': True}))
            return
        state = read(session / 'state.json')
        created = herdr(['tab', 'create', '--workspace', owner['workspace'],
                        '--cwd', state['cwd'], '--label', 'Grill', '--no-focus'], env)
        owner.update(tab=created['tab']['tab_id'], pane=created['root_pane']['pane_id'],
                     terminal=created['root_pane']['terminal_id'])
        write(path, owner)
        try:
            run_tui(owner, env, session)
        except Exception:
            # This tab was just created by us and contains only our command.
            herdr(['tab', 'close', owner['tab']], env)
            raise
        registry = DATA / 'active' / (registry_key(owner) + '.json')
        write(registry, {'session': str(session)})
        print(json.dumps({'tab': owner['tab'], 'workspace': owner['workspace'],
                          'host': owner['host'], 'session': str(session)}, ensure_ascii=False))


def finish(args):
    session = Path(args.session).resolve()
    # Called once, after the owner confirmed the final picture; an open round keeps the tab.
    status = summary(load_state(session), session)
    require(status['submitted'], 'The latest round has not been submitted; leave the tab open')
    require(not status['reopen'], 'Reopen requests are pending; they must be sent or cancelled first')
    with locked(session):
        owner = read(session / 'herdr.json')
        if owner.get('finished'):
            if is_hc(owner) and owner.get('layout_error'):
                owner['layout_error'] = hc_forget_tab(owner, hc_env(owner))
                write(session / 'herdr.json', owner)
            print(json.dumps({'finished': True, 'already_finished': True,
                              'layout_error': owner.get('layout_error')}))
            return
        layout_error = None
        if is_hc(owner):
            layout_error = hc_close(owner, session)
        elif tab_present(owner, env := owner_env(owner, session)):
            owned_pane(owner, env)
            info = herdr(['pane', 'process-info', '--pane', owner['pane']], env)['process_info']
            at_shell = info['foreground_process_group_id'] == info['shell_pid']
            processes = info.get('foreground_processes', [])
            is_tui = bool(processes) and all(runs_this_tui(p.get('argv', []), session) for p in processes)
            require(at_shell or is_tui, 'Another process occupies the Grill tab; refusing to close it')
            herdr(['tab', 'close', owner['tab']], env)
        client = Client(session)
        if client.healthy():
            client.request('/api/shutdown', {})
        else:
            with offline(session) as store:
                store.finish()
        owner['finished'] = True
        if is_hc(owner):
            owner['layout_error'] = layout_error
        write(session / 'herdr.json', owner)
        registry = DATA / 'active' / (registry_key(owner) + '.json')
        if registry.exists() and read(registry).get('session') == str(session):
            registry.unlink()
        print(json.dumps({'finished': True, 'result_file': status['result_file'],
                          'layout_error': layout_error}, ensure_ascii=False))


def agent_pane(session):
    # The lifecycle lock serializes a handoff rebind with open and finish.
    with locked(Path(session)):
        owner = read(Path(session) / 'herdr.json')
        env = owner_env(owner, session)
    pane = herdr(['pane', 'get', owner['parent_pane']], env)['pane']
    require(pane['terminal_id'] == owner['parent_terminal'], 'Original agent terminal is gone')
    return pane, env



def submit_notice(session, result=None):
    # Only the newest result file: the agent reads what changed, and the owner can open it too.
    if result and result.get('file'):
        path = result['file']
        notice = SUBMIT_NOTICE if result.get('round_id') else REOPEN_NOTICE
        return f'{notice}. Файл: {path}'
    path = read(Path(session) / 'status.json')['result_file']
    # A reopen-only submit carries no round; say so, or the agent looks for answers.
    notice = SUBMIT_NOTICE if read(path)['round_id'] else REOPEN_NOTICE
    return f'{notice}. Файл: {path}'


def notify_agent(session, result=None, target=None):
    """Type the submit notice into the agent's input, after any text already there."""
    session = Path(session)
    owner = target if target is not None else read(session / 'herdr.json')
    notice = submit_notice(session, result)
    if is_hc(owner):
        _, env = hc_agent(owner)
        # hc pastes after what the person typed, waits for a typing pause, then presses Enter.
        hc(['send', owner['parent_terminal'], notice], env)
        return
    if target is not None and not (session / 'herdr.json').exists():
        env = owner_env(owner, session)
        pane = herdr(['pane', 'get', owner['parent_pane']], env)['pane']
        require(pane['terminal_id'] == owner['parent_terminal'], 'Original agent terminal is gone')
    else:
        pane, env = agent_pane(session)
    herdr(['pane', 'send-text', pane['pane_id'], notice], env)
    # A separate Enter keeps agent TUIs from folding it into the text as a pasted newline.
    time.sleep(.2)
    herdr(['pane', 'send-keys', pane['pane_id'], 'enter'], env)


def wait(args):
    deadline = time.monotonic() + args.timeout
    path = Path(args.session) / 'status.json'
    while True:
        status = read(path)
        if status['submitted'] or time.monotonic() >= deadline:
            print(json.dumps(status, ensure_ascii=False))
            return
        time.sleep(.5)


def requirements_digest():
    return hashlib.sha256((ROOT / 'requirements.txt').read_bytes()).hexdigest()


def venv_current():
    return PYTHON.exists() and STAMP.is_file() and STAMP.read_text().strip() == requirements_digest()


def setup_venv(force=False):
    """Create or update the TUI venv. Progress goes to stderr: stdout carries only JSON."""
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / 'install.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # A concurrent open may have finished the same install while we waited.
        if not force and venv_current():
            return
        venv, requirements, digest = str(PYTHON.parent.parent), str(ROOT / 'requirements.txt'), requirements_digest()
        if shutil.which('uv'):
            steps = [] if PYTHON.exists() else [['uv', 'venv', '--python', '>=3.11', venv]]
            steps.append(['uv', 'pip', 'install', '--python', str(PYTHON), '-r', requirements])
        else:
            require(sys.version_info >= (3, 11), 'The TUI venv needs uv or Python 3.11+')
            steps = [] if PYTHON.exists() else [[sys.executable, '-m', 'venv', venv]]
            steps.append([str(PYTHON), '-m', 'pip', 'install', '-r', requirements])
        for step in steps:
            subprocess.run(step, check=True, stdout=sys.stderr)
        STAMP.write_text(digest + '\n')


def ensure_venv():
    if venv_current():
        return
    print(f'grill: installing the TUI environment into {PYTHON.parent.parent}', file=sys.stderr)
    try:
        setup_venv()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f'TUI environment install failed ({exc}); it needs uv or python3 with venv/pip '
                         'and network access. Retry with grill_herdr.py install') from exc


def install(args):
    setup_venv(force=True)
    print(json.dumps({'python': str(PYTHON)}))


def reopen(args):
    caller = context()
    entry = DATA / 'active' / (registry_key(caller) + '.json')
    require(entry.exists(), 'No Grill round registered in this workspace')
    args.session = read(entry)['session']
    args.focus = False
    open_tab(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action', required=True)
    for name, fn in [('open', open_tab), ('finish', finish), ('wait', wait)]:
        p = subs.add_parser(name)
        p.add_argument('--session', required=True)
        if name == 'open':
            p.add_argument('--focus', action='store_true', help='Deprecated compatibility flag; never switches tabs')
        if name == 'wait':
            p.add_argument('--timeout', type=float, default=45)
        p.set_defaults(func=fn)
    for name, fn in [('install', install), ('reopen', reopen)]:
        subs.add_parser(name).set_defaults(func=fn)
    args = parser.parse_args()
    try:
        args.func(args)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'grill: {exc}\n')


if __name__ == '__main__':
    main()
