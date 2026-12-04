"""Frontend adapter registry and auto-detection for grill-ui."""
import os
from pathlib import Path
from grill_ui import read, require
from frontends import herdr_mod, herdr_tab, manual

ADAPTERS = {
    herdr_tab.NAME: herdr_tab,
    herdr_mod.NAME: herdr_mod,
    manual.NAME: manual,
}


def recorded_frontend(session):
    """Return the frontend name already bound to this session, or None."""
    session = Path(session)
    meta_path = session / 'frontend.json'
    if meta_path.exists():
        name = read(meta_path).get('frontend')
        if name:
            return name
    if (session / 'herdr.json').exists():
        return herdr_tab.NAME
    return None


def resolve_frontend(session=None, requested='auto'):
    """Pick the frontend adapter for a session (reusing any already bound frontend)."""
    bound = recorded_frontend(session) if session else None
    if requested and requested != 'auto':
        require(requested in ADAPTERS, f'Unknown frontend {requested!r}; choose from {", ".join(ADAPTERS)}')
        if bound and bound != requested:
            raise ValueError(f'Session is already opened with frontend {bound!r}; cannot switch to {requested!r}')
        return ADAPTERS[requested]
    if bound:
        require(bound in ADAPTERS, f'Unknown recorded frontend {bound!r}')
        return ADAPTERS[bound]
    env_choice = os.environ.get('GRILL_UI', '').strip()
    if env_choice and env_choice != 'auto':
        require(env_choice in ADAPTERS, f'Invalid GRILL_UI={env_choice!r}; choose from {", ".join(ADAPTERS)}')
        return ADAPTERS[env_choice]
    if os.environ.get('HERDR_ENV') == '1':
        return herdr_tab
    if os.environ.get('HC_TERMINAL_ID'):
        return herdr_mod if herdr_mod.can_auto_select() else herdr_tab
    return manual
