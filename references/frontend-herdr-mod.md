# Фронтенд: Herdr app mod (`--ui herdr-mod`)

Нативный GPUI-мод `grill-ui` по умолчанию открывается **соседним pane справа от
терминала агента** в той же вкладке Herdr app (`--place pane`), либо отдельной
вкладкой `Grill` (`--place tab`), и общается с локальным сервером по [HTTP API](api.md).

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
python3 "$SKILL_DIR/scripts/grill.py" open --session "$GRILL_DIR/session" --ui herdr-mod --place tab  # отдельной вкладкой
python3 "$SKILL_DIR/scripts/grill.py" finish --session "$GRILL_DIR/session"
```

Как работает адаптер (`scripts/frontends/herdr_mod.py`):

1. Требует запуска внутри терминала Herdr app (`HC_TERMINAL_ID`, без вложенного `HERDR_ENV=1`).
2. Сохраняет родительский терминал агента в `session/notify.json` — при нажатии «Отправить все ответы» сервер сам доставит «Готово» через `hc send`.
3. Запускает `grill_ui.py serve` (Python stdlib, Textual venv не требуется).
4. Через `hc` JSON-RPC (`doc.get` / `doc.set` с CAS по версии) добавляет pane:
   `{"mod": "grill-ui", "props": {"session": "<abs-path>", "host": "<hostname>"}}`
   рядом с терминалом агента в `parent_tab` (`--place pane`, по умолчанию) или в новую вкладку `Grill` (`--place tab`).
   `herdr-app` CLI не вызывается; активная вкладка пользователя не переключается (`focused: false`).
5. Повторный `open` переиспользует существующий pane (`reused: true`), а если владелец закрыл его — создаёт снова для той же сессии.
6. `finish` удаляет из документа `herdr-app` только свой mod-pane (проверяя `pane_id`, `mod: "grill-ui"` и `props.session`), оставляя терминал агента и любые чужие панели/floating-окна нетронутыми. Если отдельная вкладка опустела, она удаляется. Затем сервер останавливается через `/api/shutdown`.

Проверяй поля JSON-ответа `open`:
- `place` (`"pane"` или `"tab"`), `tab_registered` и `named` подтверждают регистрацию в общем документе core.
- `mod_installed` показывает, найден ли мод локально (`false` нормально для удалённого хоста).
- `layout_error`: если не `null`, сообщи причину; повторный `open` или `finish` повторит операцию.

## Интерфейс и управление

- **Компактный режим для split-pane:** по умолчанию видны список вопросов слева и вопрос/ответ в центре (ширины колонок перетаскиваются и сохраняются); отдельный чат **скрыт** и открывается по кнопке **«Обсудить»** в шапке либо по `F7`. В узком pane при открытии чата список автоматически уступает место, а «← К вопросу» возвращает обратно.
- **Клавиши:** `←`/`→` переключение между списком вопросов и вариантами ответа, `↑`/`↓` перемещение по вопросам или вариантам, `Space` отметить вариант, `Enter` выбрать/подтвердить ответ, `Ctrl+Enter` / `Ctrl+S` подтвердить (в чате `Ctrl+Enter` отправить), `Ctrl+V` и `Ctrl+Shift+V` вставка в текстовые поля, `Esc` выход из текстового поля к навигации, `F2` / иконка `◧` скрыть/показать список, `F7` открыть/закрыть чат, `F3` широкий чат, `F4` поле ответа, `F6` поле чата.
- **Оформление:** Markdown в тексте вопроса, рекомендации и сообщениях чата; цвета берутся из `theme()` Herdr app; опрос сервера ставится на паузу при скрытом окне (`window()?.visible`).
- **Удалённые машины:** если space живёт на другом хосте (`hc machine`), мод автоматически ходит к `server.json` и локальному API того хоста через `exec(..., { on: machine })`.

## Проверка изменений мода

```sh
herdr-app check "$SKILL_DIR/mod/grill-ui"
python3 -m unittest discover -s "$SKILL_DIR/scripts" -p 'test_grill_frontends.py' -v
```
