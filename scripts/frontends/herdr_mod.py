"""Frontend adapter: native Herdr app GPUI mod opened as a tab in the agent's space.

Registers a mod pane (`{"mod": "grill-ui", "props": {"session": ...}}`) in the
execution core's shared `herdr-app` layout document via `hc` JSON-RPC CAS.
Never steals focus, never calls `herdr-app` CLI, and removes only its own pane
on finish while preserving any foreign panes or floating nodes the user added.
"""
import os
import secrets
import socket
from pathlib import Path
import grill_herdr as h
from grill_ui import read, require, write
from frontends.base import (
    DATA, ROOT, check_finishable, ensure_server, locked, registry_key,
    stop_server_and_finish, write_notify_target,
)

NAME = 'herdr-mod'
MOD_NAME = 'grill-ui'


def mod_source_dir():
    return ROOT / 'mod' / MOD_NAME


def herdr_app_home():
    return Path(os.environ.get('HERDR_APP_HOME', str(Path.home() / '.config/herdr-app')))


def mod_install_dir():
    return herdr_app_home() / 'mods' / MOD_NAME


def is_installed():
    return (mod_install_dir() / 'main.js').is_file()


def install(force=False):
    """Link the bundled Herdr app mod into ~/.config/herdr-app/mods/grill-ui."""
    src = mod_source_dir().resolve()
    require((src / 'main.js').is_file(), f'Bundled mod not found at {src}')
    mods_dir = herdr_app_home() / 'mods'
    mods_dir.mkdir(parents=True, exist_ok=True)
    dest = mods_dir / MOD_NAME
    if dest.is_symlink():
        if dest.resolve() == src and not force:
            return {'frontend': NAME, 'mod_dir': str(dest), 'source': str(src), 'already_installed': True}
        dest.unlink()
    elif dest.exists():
        require(force, f'{dest} already exists and is not a symlink; pass --force or remove it manually')
        import shutil
        shutil.rmtree(dest)
    dest.symlink_to(src)
    return {'frontend': NAME, 'mod_dir': str(dest), 'source': str(src), 'already_installed': False}


def can_auto_select():
    """True when running in Herdr app with the mod installed and a shared layout doc."""
    if os.environ.get('HERDR_ENV') == '1' or not os.environ.get('HC_TERMINAL_ID'):
        return False
    if not is_installed():
        return False
    try:
        caller = h.hc_context()
        env = h.hc_env(caller)
        record = h.hc_rpc('doc.get', {'name': 'herdr-app'}, env)
        doc = record.get('value')
        if not isinstance(doc, dict) or not isinstance(doc.get('spaces'), list):
            return False
        return any(s.get('id') == caller['workspace'] for s in doc['spaces'])
    except (ValueError, OSError, KeyError, TypeError):
        return False


def _has_mod_pane(node, pane_id, session_str):
    content = node.get('content', {})
    if (node.get('id') == pane_id
            and content.get('mod') == MOD_NAME
            and (content.get('props') or {}).get('session') == session_str):
        return True
    return any(_has_mod_pane(child, pane_id, session_str) for child in node.get('children', []))


def _register_mod_tab(owner, session_str, env, place='pane'):
    """Ensure the grill-ui mod pane exists in the execution core's shared layout.

    `place='pane'` (default) splits the agent's own tab horizontally so Grill
    appears right beside the agent terminal; `place='tab'` creates a separate
    tab named 'Grill'.
    """
    for _ in range(8):
        record = h.hc_rpc('doc.get', {'name': 'herdr-app'}, env)
        doc = record['value']
        require(isinstance(doc, dict) and isinstance(doc.get('spaces'), list),
                'The core has no herdr-app layout document yet')
        spaces = [s for s in doc['spaces'] if s.get('id') == owner['workspace']]
        require(len(spaces) == 1, 'Agent space is missing or ambiguous in the shared layout')
        space = spaces[0]
        existing_tab = owner.get('tab')
        existing_pane = owner.get('pane')
        matches = [t for s in doc['spaces'] for t in s.get('tabs', [])
                   if existing_tab and t.get('id') == existing_tab]
        require(len(matches) <= 1, 'Grill tab ID is ambiguous in the shared layout')
        reused = False
        if matches:
            tab = matches[0]
            require(tab in space['tabs'], 'Grill tab moved to another space')
            if existing_pane and _has_mod_pane(tab['root'], existing_pane, session_str):
                reused = True
                if owner.get('place') == 'pane' or tab.get('name') == 'Grill':
                    return {'reused': True, 'place': owner.get('place', 'tab'),
                            'tab_registered': True, 'named': True, 'layout_error': None}
                tab['name'] = 'Grill'
        if not reused:
            pane_id = 'p' + secrets.token_hex(16)
            mod_block = {
                'id': pane_id,
                'type': 'block',
                'content': {
                    'mod': MOD_NAME,
                    'props': {
                        'session': session_str,
                        'host': owner['host'],
                    },
                },
            }
            parent_tabs = [t for t in space.get('tabs', []) if t.get('id') == owner.get('parent_tab')]
            if place == 'pane' and len(parent_tabs) == 1:
                parent_tab = parent_tabs[0]
                root = parent_tab['root']
                if root.get('type') == 'row' and isinstance(root.get('children'), list):
                    root['children'].append(mod_block)
                else:
                    parent_tab['root'] = {
                        'id': 'r' + secrets.token_hex(16),
                        'type': 'row',
                        'children': [root, mod_block],
                    }
                owner['tab'] = parent_tab['id']
                owner['pane'] = pane_id
                owner['place'] = 'pane'
            else:
                tab_id = 'tb' + secrets.token_hex(16)
                owner['tab'] = tab_id
                owner['pane'] = pane_id
                owner['place'] = 'tab'
                space.setdefault('tabs', []).append({
                    'id': tab_id,
                    'name': 'Grill',
                    'root': {
                        'id': tab_id,
                        'type': 'row',
                        'children': [mod_block],
                    },
                })
        try:
            h.hc_rpc('doc.set', {'name': 'herdr-app', 'version': record['version'], 'value': doc}, env)
            return {'reused': reused, 'place': owner['place'],
                    'tab_registered': True, 'named': True, 'layout_error': None}
        except ValueError as exc:
            if ': conflict:' not in str(exc):
                raise
    raise ValueError('Shared layout kept changing; retry open to register the Grill mod pane')


def _forget_mod_tab(owner, session_str, env):
    """Remove only our mod pane from the shared layout; preserve foreign panes and floating nodes."""
    pane_id = owner.get('pane')
    if not pane_id:
        return None

    def prune(node):
        content = node.get('content', {})
        if (node.get('id') == pane_id
                and content.get('mod') == MOD_NAME
                and (content.get('props') or {}).get('session') == session_str):
            require(not node.get('floating'),
                    'Grill mod pane has floating user content; leaving its layout intact')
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
            record = h.hc_rpc('doc.get', {'name': 'herdr-app'}, env)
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
                h.hc_rpc('doc.set', {'name': 'herdr-app', 'version': record['version'], 'value': doc}, env)
                return None
            except ValueError as exc:
                if ': conflict:' not in str(exc):
                    raise
        raise ValueError('Shared layout kept changing; Grill server stopped but layout cleanup needs retry')
    except (ValueError, OSError, KeyError, TypeError) as exc:
        return str(exc)


def open_frontend(session, args=None):
    session = Path(session).resolve()
    require((session / 'state.json').is_file(), 'Initialize the grill first')
    require(os.environ.get('HERDR_ENV') != '1' and os.environ.get('HC_TERMINAL_ID'),
            'herdr-mod requires running inside a Herdr app terminal (HC_TERMINAL_ID)')
    # Auto-link the bundled mod on the local desktop machine if herdr-app config exists.
    if herdr_app_home().is_dir() and not is_installed() and (mod_source_dir() / 'main.js').is_file():
        install(force=False)
    caller = h.hc_context()
    with locked(session):
        meta_path = session / 'frontend.json'
        if meta_path.exists():
            owner = read(meta_path)
            require(owner.get('frontend') == NAME,
                    f'Session already uses frontend {owner.get("frontend")!r}')
            require(owner['host'] == caller['host'] and owner['socket'] == caller['socket']
                    and owner['workspace'] == caller['workspace'],
                    'Grill belongs to a different Herdr server/space')
            require(not owner.get('finished'), 'This grill is finished; start a new one')
        else:
            owner = {**caller, 'frontend': NAME, 'finished': False}
        env = h.hc_env(owner)
        write_notify_target(session, owner)
        ensure_server(session)
        place = getattr(args, 'place', None) or owner.get('place') or 'pane'
        layout = _register_mod_tab(owner, str(session), env, place=place)
        write(meta_path, owner)
        registry = DATA / 'active' / (registry_key(owner) + '.json')
        write(registry, {'session': str(session), 'frontend': NAME})
        return {
            'frontend': NAME,
            'tab': owner['tab'],
            'pane': owner['pane'],
            'workspace': owner['workspace'],
            'host': owner['host'],
            'session': str(session),
            'focused': False,
            'mod_installed': is_installed(),
            **layout,
        }


def alive(session):
    session = Path(session).resolve()
    meta_path = session / 'frontend.json'
    if not meta_path.exists():
        return False
    owner = read(meta_path)
    if owner.get('frontend') != NAME or owner.get('finished') or not owner.get('tab'):
        return False
    if owner.get('host') != socket.gethostname():
        return False
    try:
        env = h.hc_env(owner)
        record = h.hc_rpc('doc.get', {'name': 'herdr-app'}, env)
        doc = record.get('value') or {}
        for space in doc.get('spaces', []):
            if space.get('id') == owner['workspace']:
                for tab in space.get('tabs', []):
                    if tab.get('id') == owner['tab']:
                        return _has_mod_pane(tab['root'], owner.get('pane'), str(session))
    except (ValueError, OSError, KeyError, TypeError):
        return False
    return False


def close_frontend(session, args=None):
    session = Path(session).resolve()
    status = check_finishable(session)
    with locked(session):
        meta_path = session / 'frontend.json'
        owner = read(meta_path)
        require(owner.get('frontend') == NAME,
                f'Session uses frontend {owner.get("frontend")!r}, not {NAME!r}')
        env = h.hc_env(owner)
        if owner.get('finished'):
            if owner.get('layout_error'):
                owner['layout_error'] = _forget_mod_tab(owner, str(session), env)
                write(meta_path, owner)
            return {'frontend': NAME, 'finished': True, 'already_finished': True,
                    'layout_error': owner.get('layout_error')}
        layout_error = _forget_mod_tab(owner, str(session), env)
        stop_server_and_finish(session)
        owner['finished'] = True
        owner['layout_error'] = layout_error
        write(meta_path, owner)
        registry = DATA / 'active' / (registry_key(owner) + '.json')
        if registry.exists() and read(registry).get('session') == str(session):
            registry.unlink()
        return {'frontend': NAME, 'finished': True, 'result_file': status['result_file'],
                'layout_error': layout_error}
