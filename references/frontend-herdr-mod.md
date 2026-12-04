# Фронтенд: Herdr app mod (`--ui herdr-mod`)

Нативный GPUI-мод `grill-ui` открывается отдельной вкладкой в space агента внутри
Herdr app и общается с локальным сервером по [HTTP API](api.md).

## Установка

Мод поставляется внутри скилла в `mod/grill-ui/`. Ссылка в `~/.config/herdr-app/mods/grill-ui`
создаётся командой:

```sh
python3 "$SKILL_DIR/scripts/grill.py" install --ui herdr-mod
```

При локальном `grill.py open --ui herdr-mod` ссылка создаётся автоматически, если
каталог `~/.config/herdr-app` существует на этой машине. На удалённом хосте мод
должен быть установлен на клиентской машине с окном Herdr app.

## Открытие, переиспользование и закрытие

```sh
python3 "$SKILL_DIR/scripts/grill.py" open --session "$GRILL_DIR/session" --ui herdr-mod
python3 "$SKILL_DIR/scripts/grill.py" finish --session "$GRILL_DIR/session"
```

Как работает адаптер (`scripts/frontends/herdr_mod.py`):

1. Требует запуска внутри терминала Herdr app (`HC_TERMINAL_ID`, без вложенного `HERDR_ENV=1`).
2. Сохраняет родительский терминал агента в `session/notify.json` — при нажатии «Отправить все ответы» сервер сам доставит «Готово» через `hc send`.
3. Запускает `grill_ui.py serve` (Python stdlib, Textual venv не требуется).
4. Через `hc` JSON-RPC (`doc.get` / `doc.set` с CAS по версии) добавляет в space агента вкладку `Grill` с pane:
   `{"mod": "grill-ui", "props": {"session": "<abs-path>", "host": "<hostname>"}}`.
   `herdr-app` CLI не вызывается; активная вкладка пользователя не переключается (`focused: false`).
5. Повторный `open` переиспользует существующую вкладку (`reused: true`), а если владелец закрыл её — создаёт новую для той же сессии.
6. `finish` удаляет из документа `herdr-app` только свой mod-pane (проверяя `pane_id`, `mod: "grill-ui"` и `props.session`), сохраняя чужие split-панели и floating-окна. Если вкладка опустела, она удаляется. Затем сервер останавливается через `/api/shutdown`.

Проверяй поля JSON-ответа `open`:
- `tab_registered` и `named` подтверждают регистрацию вкладки «Grill» в общем документе core.
- `mod_installed` показывает, найден ли мод локально (`false` нормально для удалённого хоста).
- `layout_error`: если не `null`, сообщи причину; повторный `open` или `finish` повторит операцию.

## Интерфейс и управление

- **Три столбца:** список раундов и вопросов слева, вопрос и форма ответа в центре, отдельный чат справа.
- **Клавиши:** `↑`/`↓` смена вопроса, `Ctrl+Enter` подтвердить ответ / отправить сообщение, `Ctrl+S` подтвердить ответ, `F2` скрыть/показать список, `F7` скрыть/показать чат, `F3` развернуть чат на всю ширину, `F4` фокус в поле ответа, `F6` фокус в поле чата.
- **Оформление:** Markdown в тексте вопроса, рекомендации и сообщениях чата; цвета берутся из `theme()` Herdr app; опрос сервера автоматически ставится на паузу при скрытом окне (`window()?.visible`).
- **Удалённые машины:** если space живёт на другом хосте (`hc machine`), мод автоматически ходит к `server.json` и локальному API того хоста через `exec(..., { on: machine })`.

## Проверка изменений мода

```sh
herdr-app check "$SKILL_DIR/mod/grill-ui"
python3 -m unittest discover -s "$SKILL_DIR/scripts" -p 'test_grill_frontends.py' -v
```
