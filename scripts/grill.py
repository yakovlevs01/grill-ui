#!/usr/bin/env python3
"""UI-agnostic lifecycle entrypoint for grill-ui.

Commands:
  init       Create a grill session with the first round
  add-round  Append the next frontier round to an existing session
  open       Start the local backend server and open/reuse a UI frontend
  status     Print submission progress and latest result file path
  wait       Block until the latest round is submitted or timeout expires
  finish     Close the frontend, stop the server, and mark the grill finished
  install    Install frontend dependencies (TUI venv and/or Herdr app mod)
  reopen     Reopen the active grill of the current Herdr workspace/space
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

# Ensure sibling modules under scripts/ are importable regardless of cwd.
SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import grill_herdr as h
import grill_ui as g
from grill_harness import HARNESSES
from frontends import ADAPTERS, recorded_frontend, resolve_frontend
from frontends.base import DATA, registry_key, wait_for_submit


def cmd_open(args):
    session = Path(args.session).resolve()
    adapter = resolve_frontend(session, args.ui)
    result = adapter.open_frontend(session, args)
    print(json.dumps(result, ensure_ascii=False))


def cmd_finish(args):
    session = Path(args.session).resolve()
    bound = recorded_frontend(session)
    g.require(bound, 'No frontend recorded for this session; stop the server or pass a session opened with open')
    adapter = resolve_frontend(session, bound)
    result = adapter.close_frontend(session, args)
    print(json.dumps(result, ensure_ascii=False))


def cmd_wait(args):
    status = wait_for_submit(args.session, args.timeout)
    print(json.dumps(status, ensure_ascii=False))


def cmd_status(args):
    info = g.summary(g.load_state(args.session), args.session)
    bound = recorded_frontend(args.session)
    if bound:
        info['frontend'] = bound
    print(json.dumps(info, ensure_ascii=False))


def cmd_install(args):
    targets = ['herdr-tab', 'herdr-mod'] if args.ui == 'all' else [args.ui]
    results = {}
    for name in targets:
        results[name] = ADAPTERS[name].install(force=args.force)
    print(json.dumps(results if len(targets) > 1 else results[targets[0]], ensure_ascii=False))


def cmd_reopen(args):
    caller = h.context()
    entry = DATA / 'active' / (registry_key(caller) + '.json')
    g.require(entry.exists(), 'No Grill round registered in this workspace')
    info = g.read(entry)
    session = Path(info['session']).resolve()
    requested = args.ui if args.ui != 'auto' else (info.get('frontend') or 'auto')
    adapter = resolve_frontend(session, requested)
    result = adapter.open_frontend(session, argparse.Namespace(session=str(session), focus=False, no_notify=False))
    print(json.dumps(result, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action', required=True)

    p = subs.add_parser('init')
    p.add_argument('--round', required=True)
    p.add_argument('--session', required=True)
    p.add_argument('--cwd', default=os.getcwd())
    p.add_argument('--model')
    p.add_argument('--effort')
    p.add_argument('--harness', choices=sorted(HARNESSES))
    p.add_argument('--parent-thread')
    p.set_defaults(func=g.prepare)

    p = subs.add_parser('add-round')
    p.add_argument('--round', required=True)
    p.add_argument('--session', required=True)
    p.set_defaults(func=g.add_round)

    p = subs.add_parser('open')
    p.add_argument('--session', required=True)
    p.add_argument('--ui', choices=['auto', *ADAPTERS.keys()], default='auto')
    p.add_argument('--place', choices=['pane', 'tab'], default=None,
                   help='Placement for herdr-mod: side-by-side pane in agent tab (default) or separate tab')
    p.add_argument('--focus', action='store_true', help='Deprecated compatibility flag; never switches tabs')
    p.add_argument('--no-notify', action='store_true', help='Disable automatic parent-agent notification (manual mode)')
    p.set_defaults(func=cmd_open)

    p = subs.add_parser('status')
    p.add_argument('--session', required=True)
    p.set_defaults(func=cmd_status)

    p = subs.add_parser('wait')
    p.add_argument('--session', required=True)
    p.add_argument('--timeout', type=float, default=45)
    p.set_defaults(func=cmd_wait)

    p = subs.add_parser('finish')
    p.add_argument('--session', required=True)
    p.set_defaults(func=cmd_finish)

    p = subs.add_parser('install')
    p.add_argument('--ui', choices=['all', *ADAPTERS.keys()], default='all')
    p.add_argument('--force', action='store_true')
    p.set_defaults(func=cmd_install)

    p = subs.add_parser('reopen')
    p.add_argument('--ui', choices=['auto', *ADAPTERS.keys()], default='auto')
    p.set_defaults(func=cmd_reopen)

    args = parser.parse_args()
    try:
        args.func(args)
    except (ValueError, OSError, KeyError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'grill: {exc}\n')


if __name__ == '__main__':
    main()
