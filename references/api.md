# Grill UI HTTP API & Frontend Contract

Любой интерфейс (TUI, Herdr app mod, браузер, сторонний клиент) общается с
локальным сервером `scripts/grill_ui.py serve --session <dir>` по одному и тому же
HTTP JSON API. Доставка «Готово» родительскому агенту выполняется сервером при
`POST /api/submit` — клиенту не нужно знать про `hc`, `herdr` или терминал агента.

## Подключение и безопасность

Сервер слушает только `127.0.0.1` и записывает endpoint в `session/server.json`:

```json
{
  "pid": 12345,
  "url": "http://127.0.0.1:41234/#<capability-token>",
  "instance": "<32-hex>"
}
```

Клиент перечитывает `server.json` при сбое соединения (перезапуск сервера меняет порт и токен).

Обязательные проверки на каждый запрос:
- `Host`: ровно `127.0.0.1:<port>`.
- `Origin`: отсутствует (CLI/TUI/Herdr mod) либо ровно `http://127.0.0.1:<port>` (браузер с того же сервера). Любой другой `Origin` отклоняется с `403`.
- `X-Grill-Token`: значение из `#fragment` URL в `server.json` (constant-time compare).
- `POST`: `Content-Type: application/json`, тело — JSON-объект; лимит размера `200 KB` (`4 MB` для `/api/round`).

Ошибки возвращают JSON `{"error": "<причина>"}` со статусами `400` (валидация/состояние), `403` (авторизация/Origin/Host), `404` (маршрут).

## Эндпоинты

### `GET /api/health`
Проверка живости и принадлежности сессии.
Ответ `200`: `{"instance": "<hex>", "session": "<abs-path>"}`.

### `GET /api/state?since=<version>`
Полный снимок grill или маркер отсутствия изменений. Рекомендуемый интервал опроса — `300 ms` (при скрытом окне пауза).

- Если `since` совпадает с текущей версией сервера:
  `{"unchanged": true, "version": "<version>"}`
- Иначе:
  ```json
  {
    "rounds": [ /* массив round JSON в порядке добавления */ ],
    "submitted_rounds": ["r1"],
    "submissions": ["submissions/0001.json"],
    "reopen": {"Q1": "Причина пересмотра"},
    "finished": false,
    "runtime": {"harness": "codex", "model": "...", "effort": "..."},
    "parent_runtime": {"harness": "codex", "model": "...", "effort": "..."},
    "cwd": "/abs/project/path",
    "answers": {
      "Q1": {"selected": ["opt1"], "text": "", "confirmed": true}
    },
    "branches": {
      "Q1": {
        "thread_id": "sess-123",
        "runtime": {"harness": "codex", "model": "...", "effort": "..."},
        "messages": [{"role": "user", "text": "..."}, {"role": "assistant", "text": "..."}],
        "status": "idle | running | error",
        "error": null,
        "activity": "читает файл",
        "started_at": 1700000000.0,
        "partial": "стримящийся фрагмент ответа",
        "summary": "последний сгенерированный черновик ответа",
        "input_draft": "неотправленный текст в поле чата"
      }
    },
    "numbers": {"Q1": 1, "Q2": 2},
    "notify": {
      "file": "/abs/session/submissions/0001.json",
      "round_id": "r1",
      "status": "pending | sent | failed | none",
      "error": null,
      "message": "Отправлено, агент получил «Готово»…"
    },
    "version": "1700000000000000001"
  }
  ```

`notify` равен `null` до первой отправки и сбрасывается при добавлении нового раунда.

### `GET /api/catalog`
Список доступных харнессов, моделей и уровней effort (грузится в фоне при старте сервера, ожидание ответа до 2 с).
Ответ `200`: `{"ready": true, "harnesses": {"codex": {...}, "claude": {...}}}`.

### `POST /api/answer`
Сохранение и/или подтверждение ответа на вопрос текущего (открытого) раунда.
Тело: `{"question_id": "Q1", "selected": ["opt1"], "text": "...", "confirmed": true}`
Правила: `selected` не содержит дубликатов и неизвестных ID; в `single` не больше 1 варианта; в `text` список `selected` пуст; `confirmed: true` требует непустого `selected` или непустого `text`.
Ответ `200`: `{"ok": true}`.

### `POST /api/draft`
Сохранение черновика сообщения в поле ввода чата вопроса.
Тело: `{"question_id": "Q1", "text": "..."}`
Ответ `200`: `{"ok": true}`.

### `POST /api/reopen`
Запрос пересмотра отправленного ответа (`reason`: непустая строка) или его отмена (`reason: null`).
Тело: `{"question_id": "Q1", "reason": "Новые факты"}`
Ответ `200`: `{"ok": true}`.

### `POST /api/chat`
Отправка сообщения в отдельный чат вопроса (`summarize: false`) или запрос черновика ответа (`summarize: true`, `message` любой непустой, например `"summary"`).
Тело: `{"question_id": "Q1", "message": "...", "summarize": false}`
Не повторять автоматически при обрыве HTTP-ответа: перечитай `/api/state` перед повтором.
Ответ `200`: `{"ok": true}`.

### `POST /api/stop`
Остановка активного хода в чате вопроса.
Тело: `{"question_id": "Q1"}`
Ответ `200`: `{"ok": true}`.

### `POST /api/runtime`
Смена харнесса/модели/effort для новых чатов; при `restart: true` сбрасывает чат указанного `question_id` (не должно быть активного хода).
Тело: `{"runtime": {"harness": "claude", "model": "opus", "effort": "high"}, "question_id": "Q1", "restart": false}`
Ответ `200`: `{"ok": true}`.

### `POST /api/submit`
Отправка открытого раунда (все ответы подтверждены, нет активных чатов в этом раунде) и/или накопленных запросов `reopen`. Пишет неизменяемый `submissions/NNNN.json` и асинхронно уведомляет родительского агента, если настроена доставка (`notify.json` / `herdr.json`).
Тело: `{}`
Ответ `200`:
```json
{
  "round_id": "r1",
  "submitted_at": 1700000000.0,
  "answers": [{"question_id": "Q1", "number": 1, "selected": ["opt1"], "text": ""}],
  "reopen": [],
  "file": "/abs/session/submissions/0001.json",
  "notify": {"file": "...", "round_id": "r1", "status": "pending", "error": null, "message": "..."}
}
```
Итог доставки (`sent` / `failed`) приходит через обычный опрос `/api/state?since=` в поле `notify`.

### `POST /api/round`
Добавление нового раунда (вызывается `grill.py add-round`, когда сервер запущен). Требует отправленного предыдущего раунда, уникальных ID раунда и вопросов.
Тело: `{"round": { /* валидный round JSON */ }}`
Ответ `200`: `{"ok": true}`.

### `POST /api/shutdown`
Помечает grill завершённым (`finished: true`, требует отправленного последнего раунда и отсутствия неотправленных `reopen`) и останавливает сервер.
Тело: `{}`
Ответ `200`: `{"ok": true}`.

## Контракт frontend-адаптера

Новый интерфейс добавляется как модуль `scripts/frontends/<name>.py` и регистрируется в `ADAPTERS` в `scripts/frontends/__init__.py`:

- `NAME: str` — идентификатор для `--ui <name>` и `GRILL_UI`.
- `open_frontend(session, args) -> dict` — запускает сервер (`ensure_server`), при необходимости сохраняет `notify.json`, открывает или переиспользует UI, пишет `session/frontend.json`, возвращает JSON-отчёт.
- `alive(session) -> bool` — жив ли клиент/вкладка.
- `close_frontend(session, args=None) -> dict` — проверяет `check_finishable(session)`, закрывает только свой UI, вызывает `stop_server_and_finish(session)`, возвращает JSON-отчёт.
- `install(force=False) -> dict` — установка зависимостей/мода фронтенда.
