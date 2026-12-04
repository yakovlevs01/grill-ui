"""Frontend adapter: server-only mode for external/manual clients (standalone TUI, browser, etc.)."""
import os
import shlex
import socket
from pathlib import Path
import grill_herdr as h
import grill_notify
from grill_client import Client
from grill_ui import read, require, write
from frontends.base import (
    PYTHON, ROOT, check_finishable, ensure_server, locked,
    stop_server_and_finish, write_notify_target,
)

NAME = 'manual'


def _detect_caller_notify():
    if os.environ.get('HERDR_ENV') == '1' or os.environ.get('HC_TERMINAL_ID'):
        try:
            return h.context()
        except (ValueError, OSError):
            return None
    return None


def open_frontend(session, args=None):
    session = Path(session).resolve()
    require((session / 'state.json').is_file(), 'Initialize the grill first')
    with locked(session):
        meta_path = session / 'frontend.json'
        if meta_path.exists():
            owner = read(meta_path)
            require(owner.get('frontend') == NAME,
                    f'Session already uses frontend {owner.get("frontend")!r}')
            require(not owner.get('finished'), 'This grill is finished; start a new one')
        else:
            owner = {'frontend': NAME, 'host': socket.gethostname(), 'finished': False}
        if not (session / 'notify.json').exists() and not getattr(args, 'no_notify', False):
            target = _detect_caller_notify()
            if target:
                write_notify_target(session, target)
        ensure_server(session)
        info = read(session / 'server.json')
        write(meta_path, owner)
        tui_cmd = shlex.join([str(PYTHON), str(ROOT / 'scripts/grill_tui.py'), '--session', str(session)])
        return {
            'frontend': NAME,
            'session': str(session),
            'host': owner['host'],
            'url': info['url'],
            'tui_command': tui_cmd,
            'notify_configured': grill_notify.has_target(session),
        }


def alive(session):
    return Client(session).healthy()


def close_frontend(session, args=None):
    session = Path(session).resolve()
    status = check_finishable(session)
    with locked(session):
        meta_path = session / 'frontend.json'
        owner = read(meta_path) if meta_path.exists() else {'frontend': NAME}
        if owner.get('finished'):
            return {'frontend': NAME, 'finished': True, 'already_finished': True}
        stop_server_and_finish(session)
        owner['finished'] = True
        write(meta_path, owner)
        return {'frontend': NAME, 'finished': True, 'result_file': status['result_file']}


def install(force=False):
    return {'frontend': NAME, 'ready': True}
