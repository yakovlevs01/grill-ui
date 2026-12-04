"""Frontend adapter: Textual TUI running in a Herdr tab (Herdr app `hc` or legacy `herdr`)."""
import contextlib
import io
import json
from pathlib import Path
import grill_herdr as h
from grill_ui import read, write

NAME = 'herdr-tab'


def open_frontend(session, args):
    session = Path(session).resolve()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        h.open_tab(h.argparse.Namespace(session=str(session), focus=getattr(args, 'focus', False)))
    result = json.loads(buf.getvalue())
    result['frontend'] = NAME
    meta_path = session / 'frontend.json'
    meta = read(meta_path) if meta_path.exists() else {}
    meta.update(frontend=NAME, finished=False)
    write(meta_path, meta)
    return result


def alive(session):
    return h.tui_alive(session)


def close_frontend(session, args=None):
    session = Path(session).resolve()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        h.finish(h.argparse.Namespace(session=str(session)))
    result = json.loads(buf.getvalue())
    result['frontend'] = NAME
    meta_path = session / 'frontend.json'
    if meta_path.exists():
        meta = read(meta_path)
        meta['finished'] = True
        write(meta_path, meta)
    return result


def install(force=False):
    h.setup_venv(force=force)
    return {'frontend': NAME, 'python': str(h.PYTHON)}
