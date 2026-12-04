# Фронтенды: Herdr TUI (`--ui herdr-tab`) и автономный режим (`--ui manual`)

## TUI во вкладке Herdr (`--ui herdr-tab`)

Textual TUI (`scripts/grill_tui.py`) работает как чистый клиент [HTTP API](api.md)
и не зависит от Herdr напрямую: уведомление агента выполняет сервер.
Адаптер `scripts/frontends/herdr_tab.py` (и совместимая обёртка `scripts/grill_herdr.py`)
поддерживает два варианта Herdr, определяя активный автоматически:

- **Herdr app (`hc`, `HC_TERMINAL_ID`):** запускает TUI программой нового терминала `hc run --no-parent` с метками `herdr.space` и `herdr.tab`, регистрирует название «Grill» в общем документе `herdr-app` через `doc.get` / `doc.set` (CAS). Локальный `herdr-app` не вызывается; фокус не переключается.
- **Herdr 0.9+ (мультиплексор `herdr`, `HERDR_ENV=1`):** создаёт tab Grill в текущем workspace (`--no-focus`), привязанный к socket identity. Если старый Herdr запущен внутри терминала Herdr app, выбирается он. Поддерживаются `herdr machine` и `herdr server live-handoff`.

### Venv и установка

TUI использует отдельное окружение `${XDG_DATA_HOME:-~/.local/share}/grill-ui/venv`
с закреплённым Textual (`requirements.txt`). `open --ui herdr-tab` создаёт или
обновляет его сам по sha256 `requirements.txt` (нужен `uv` или Python 3.11+ с venv/pip и сеть).
Заранее или после ошибки:

```sh
python3 "$SKILL_DIR/scripts/grill.py" install --ui herdr-tab
herdr plugin link "$SKILL_DIR"   # только для старого Herdr 0.9+
```

Повторно открыть последний grill текущего workspace/space вручную:
`sh "$SKILL_DIR/scripts/grill-open"` (или действие `local.grill-ui.reopen` в старом Herdr).

### Запуск и проверка ответа `open`

```sh
python3 "$SKILL_DIR/scripts/grill.py" open --session "$GRILL_DIR/session" --ui herdr-tab
python3 "$SKILL_DIR/scripts/grill.py" finish --session "$GRILL_DIR/session"
```

- `open` ждёт, пока TUI возьмёт `tui.lock` (таймаут 20 с). Повторный `open` переиспользует вкладку; после закрытия вкладки вручную открывает новую для той же сессии.
- В Herdr app проверь поля `tui_started`, `tab_registered`, `named` и `layout_error`. Успешный запуск TUI сам по себе не подтверждает запись названия; если `named: false`, не объявляй вкладку названной. Повторный `open` повторит регистрацию без создания второго терминала.
- `finish` проверяет принадлежность вкладки/терминала (в Herdr app по случайной метке `herdr.tab`; в старом Herdr по host, socket identity, workspace, tab, pane, terminal, с автоматическим rebind при live-handoff). Чужие панели и процессы не закрываются.

### Управление в TUI

- **Навигация:** мышь, `Tab`, стрелки (`↑`/`↓` в списке сразу показывают вопрос, `→`/`Enter` к ответу, `←` обратно в список).
- **Панели и фокус:** `F2` список вопросов, `F7` обсуждение, `F3` чат на всю ширину, `F4` поле ответа, `F5` выбор агента (CLI/модель/effort/«Новый чат»), `F6` поле сообщения.
- **Ответы:** `Пробел` в списке вариантов переключает выбор; `Enter` или `Ctrl+S` подтверждает непустой ответ и переходит к следующему неподтверждённому. `Enter` в поле сообщения отправляет его; `Shift+Enter` / `Ctrl+J` — перенос строки. `Ctrl+Q` закрывает TUI, сервер остаётся работать.
- **Узкий экран (< 110 колонок, телефон через web ui):** один столбец, крупная нижняя панель («Вопросы» / «Чат» / «Подтвердить ›» или «Отправить все ответы»), футер и F-подсказки скрыты.
- **Устойчивость:** при временной потере сервера неотправленные правки сохраняются в `session/tui-pending.json` и досылаются автоматически.

## Автономный режим (`--ui manual`)

Используется вне Herdr или когда клиент открывается отдельно (свой терминал, браузер, сторонний клиент):

```sh
python3 "$SKILL_DIR/scripts/grill.py" open --session "$GRILL_DIR/session" --ui manual
```

Команда поднимает только локальный HTTP-сервер и возвращает JSON с `url`, `tui_command`
и `notify_configured`. Передай владельцу команду запуска TUI (если venv нет — сначала `grill.py install --ui herdr-tab`):

```sh
"${XDG_DATA_HOME:-$HOME/.local/share}/grill-ui/venv/bin/python" \
  "$SKILL_DIR/scripts/grill_tui.py" --session "$GRILL_DIR/session"
```

Вне Herdr `notify_configured` равен `false` — владелец возвращается и пишет «Готово» сам.
Завершение в конце grill выполняется той же командой `grill.py finish --session "$GRILL_DIR/session"`.

## Примечания по Textual и проверкам

Textual закреплён на `8.2.8`: переопределён приватный driver hook для cell-mouse + SIGWINCH без pixel-mouse.
После обновлений проверяй:

```sh
"$TUI_PYTHON" -m unittest discover -s "$SKILL_DIR/scripts" -p 'test_grill*.py' -v
"$TUI_PYTHON" "$SKILL_DIR/scripts/smoke_grill_hc.py" --remote
"$TUI_PYTHON" "$SKILL_DIR/scripts/smoke_grill.py"
```
