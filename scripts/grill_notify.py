"""Server-side agent notification on grill submission.

Delivery is configured per session via notify.json (or legacy herdr.json) when
a frontend opens the session, so any UI (TUI, Herdr mod, browser) wakes the
parent agent through the same backend path.
"""
import subprocess
import time
from pathlib import Path
from grill_ui import read, require

SUBMIT_NOTICE = 'Готово: ответы Grill отправлены'
REOPEN_NOTICE = 'Готово: запрос на пересмотр Grill отправлен'
SUBMITTED = 'Все ответы отправлены. Перейдите во вкладку агента и напишите «Готово».'
AGENT_NOTIFIED = 'Отправлено, агент получил «Готово» и путь к новому файлу: {path}'
PENDING_NOTICE = 'Отправлено, уведомляю агента…'


def load_target(session):
    """Return the configured notification target dict, or None when unconfigured."""
    session = Path(session)
    notify_file = session / 'notify.json'
    if notify_file.exists():
        target = read(notify_file)
        if not isinstance(target, dict) or target.get('backend') == 'none':
            return None
        return target
    herdr_file = session / 'herdr.json'
    if herdr_file.exists():
        target = read(herdr_file)
        if isinstance(target, dict):
            return target
    return None


def has_target(session):
    return load_target(session) is not None


def format_notice(result_file, round_id):
    prefix = SUBMIT_NOTICE if round_id else REOPEN_NOTICE
    return f'{prefix}. Файл: {result_file}'


def notice_from_session(session, result=None):
    if result and result.get('file'):
        return format_notice(result['file'], result.get('round_id'))
    path = read(Path(session) / 'status.json')['result_file']
    return format_notice(path, read(path).get('round_id'))


def deliver(session, result=None):
    """Deliver the submit notice to the configured parent agent terminal.

    Returns True when delivered, False when no target is configured, and raises
    on delivery errors so the caller can surface them to the UI.
    """
    session = Path(session)
    target = load_target(session)
    if target is None:
        return False
    import grill_herdr
    grill_herdr.notify_agent(session, result=result, target=target)
    return True
