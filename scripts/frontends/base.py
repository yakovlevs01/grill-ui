"""Shared lifecycle helpers used by all grill-ui frontend adapters."""
import fcntl
import hashlib
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from grill_client import Client
from grill_ui import load_state, offline, read, require, summary, write

ROOT = Path(__file__).resolve().parent.parent.parent
DATA = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share'))) / 'grill-ui'
PYTHON = DATA / 'venv/bin/python'


def server_python():
    """Python executable for grill_ui.py serve (stdlib only, Python 3.11+)."""
    if sys.version_info >= (3, 11):
        return sys.executable
    if PYTHON.exists():
        return str(PYTHON)
    return sys.executable


@contextmanager
def locked(session):
    with (Path(session) / 'lifecycle.lock').open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def ensure_server(session, python_bin=None):
    """Ensure the loopback HTTP backend server is running for this session."""
    session = Path(session).resolve()
    client = Client(session)
    if client.healthy():
        return client
    exe = str(python_bin or server_python())
    with (session / 'server.log').open('ab') as log:
        proc = subprocess.Popen([exe, str(ROOT / 'scripts/grill_ui.py'),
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


def stop_server_and_finish(session):
    """Ask the live server to finish and shut down, or finish offline under server.lock."""
    session = Path(session).resolve()
    client = Client(session)
    if client.healthy():
        client.request('/api/shutdown', {})
    else:
        with offline(session) as store:
            store.finish()


def check_finishable(session):
    """Verify the grill has no open round or unsent reopen requests."""
    status = summary(load_state(session), session)
    require(status['submitted'], 'The latest round has not been submitted; leave the UI open')
    require(not status['reopen'], 'Reopen requests are pending; they must be sent or cancelled first')
    return status


def wait_for_submit(session, timeout=45):
    deadline = time.monotonic() + timeout
    path = Path(session) / 'status.json'
    while True:
        status = read(path)
        if status['submitted'] or time.monotonic() >= deadline:
            return status
        time.sleep(.5)


def write_notify_target(session, target):
    """Persist parent-agent wakeup metadata for Store.submit()."""
    if not target:
        return
    keys = ('backend', 'host', 'socket', 'socket_identity', 'env', 'hc',
            'workspace', 'parent_tab', 'parent_pane', 'parent_terminal',
            'parent_created', 'parent_shell')
    clean = {k: target[k] for k in keys if k in target}
    write(Path(session) / 'notify.json', clean)
