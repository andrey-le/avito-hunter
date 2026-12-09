# Архитектура Avito Hunter

Назначение: описать, из каких процессов и модулей состоит приложение, как они
запускаются и взаимодействуют. Это технический документ для сопровождения и
разработки; пользовательская инструкция — в [README.md](../README.md).

## Общая схема

Avito Hunter — одно Python-приложение с локальным Web UI. В одном процессе
работают FastAPI/uvicorn и встроенный планировщик; сборщик Avito запускается
отдельным дочерним процессом. SQLite — единственное постоянное хранилище.
AI-провайдер и Telegram — необязательные внешние интеграции.

```mermaid
flowchart TD
    U[Пользователь] -->|браузер| W[Web UI<br/>FastAPI + uvicorn]
    W -->|читает и пишет| DB[(SQLite)]
    W -->|очередь и статус| S[Scheduler<br/>поток в том же процессе]
    S -->|читает расписание| DB
    S -->|запускает дочерний процесс| C[Collector<br/>Chromium + Playwright]
    C -->|публичная выдача| A[Avito]
    C -->|импорт объявлений| DB
    S -->|после сбора| AI[AI Provider<br/>OpenAI Compatible API]
    AI -->|результат анализа| DB
    S -->|очередь уведомлений| T[Telegram Bot API]
    T -->|история доставки| DB
```

## Компоненты

| Компонент | Файл | Роль |
|---|---|---|
| Точка входа | `app.py` | Запускает Web UI и встроенный планировщик, разбирает CLI |
| Пути | `app_paths.py` | Единая конфигурация `--data-dir`/`AVITO_DATA_DIR` и всех путей |
| Web UI | `web_app.py` | FastAPI-приложение, HTML-страницы, JSON API, lifespan |
| Планировщик | `scheduler.py` | Цикл очереди, запуск сборщика, логирование, блокировка |
| Менеджер планировщика | `scheduler_manager.py` | Владеет потоком, lock, stop/wake, завершением дерева процессов |
| Сборщик | `public_search_probe.py` | Chromium/Playwright, извлечение карточек, импорт в SQLite |
| Прокси | `proxy_manager.py` | Парсер списка, проверка, выбор режима, журнал `proxy_events` |
| Слой БД | `avito_db.py` | Схема, миграции, запросы, настройки, CLI |
| AI-провайдер | `ai_provider.py` | HTTP-клиент OpenAI Compatible API |
| AI-схема | `ai_analysis.py` | Промпт, JSON-схема, валидация результата |
| AI-сервис | `ai_analysis_service.py` | Ручной анализ, выбор профиля, блокировки, сохранение |
| Авто-AI | `ai_auto_analysis.py` | Фоновый поток автоматического анализа |
| Telegram | `telegram_notifier.py` | Профили, привязки, outbox, фильтры, отправка, история, мониторинг |
| Обслуживание | `maintenance.py` | Резервные копии, очистка, ротация |
| Перенос | `backup_service.py` | Полный экспорт/импорт установки (ZIP, секреты, откат) |
| Секреты | `secret_store.py` | AES-256-GCM, PBKDF2, конверт `AHSE` |

FastAPI создаётся с `telemetry={"logs": False}`: встроенное
OpenTelemetry-логирование FastAPI не используется приложением и несовместимо
с `opentelemetry-api` 1.46 (там аргументы `get_logger` стали keyword-only).
Tracing и metrics не отключаются. На старых FastAPI без параметра `telemetry`
ключ не передаётся.

## Жизненный цикл

### Запуск `python app.py`

1. `app.py` разбирает аргументы и настраивает логирование в `scheduler.log`.
2. Если не указан `--no-scheduler`, создаётся `SchedulerManager`. Он проверяет
   `<db>.lock`; если lock уже занят, приложение завершается с кодом `2`.
3. `web_app.create_app()` создаёт FastAPI-приложение.
4. В lifespan приложения:
   - `avito_db.init_db()` создаёт или мигрирует схему;
   - `avito_db.recover_stale_scans()` закрывает зависшие записи `running`;
   - выполняется обслуживание хранилища (`maintenance.run_storage_maintenance`);
   - `SchedulerManager.start()` захватывает lock и запускает поток.
5. `uvicorn.run()` запускает HTTP-сервер в основном потоке с одним worker.
6. При Ctrl+C или SIGTERM uvicorn завершает lifespan: `SchedulerManager.stop()`
   останавливает поток, при необходимости завершает дерево процессов сборщика
   и освобождает lock.

### Режимы запуска

| Команда | Что запускается |
|---|---|
| `python app.py` | Web UI + встроенный Scheduler |
| `python app.py --no-scheduler` | только Web UI |
| `python app.py --show-browser` | Web UI + Scheduler, сборщик с видимым окном |
| `python web_app.py` | только Web UI (совместимый режим) |
| `python scheduler.py` | standalone-планировщик без Web UI |
| `python scheduler.py --once` | один проход очереди и выход |

`web_app.py` и `scheduler.py` сохранены для диагностики и обратной
совместимости. В обычной работе используется `app.py`.

## Процессы и потоки

| Поток/процесс | Где создаётся | Назначение |
|---|---|---|
| Основной поток | `app.py` | uvicorn, HTTP-запросы, lifespan |
| `scheduler` | `SchedulerManager.start()` | цикл очереди, сбор, Telegram outbox |
| `avito-ai-auto` | `AutoAnalysisRunner.start()` | автоматический AI-анализ после сбора |
| Дочерний процесс сборщика | `CollectorRunner` | `public_search_probe.py` с Chromium |

Браузер открывает только сборщик. Web UI никогда не запускает Playwright
внутри HTTP-запроса. AI-анализ также не выполняется в процессе сборщика: он
запускается после записи результатов в SQLite.

## Взаимодействие Web UI, Scheduler и Collector

### Ручной запуск поиска

`POST /api/searches/{id}/run`:

1. Проверяет, что поиск существует и включён.
2. Если этот поиск уже выполняется, возвращает `409`.
3. Ставит `next_run_at` на текущее время (`schedule_search_now`).
4. Если встроенный планировщик работает, вызывает `manager.wake()` и
   возвращает `queued` или `already_queued`.
5. Если планировщик не работает, запускает отдельный `scheduler.py --once`
   и возвращает `started`.

Повторные нажатия не создают второй экземпляр Playwright: lock
`<db>.lock` удерживается одним процессом.

### Очередь

Планировщик выбирает включённые поиски, у которых
`next_run_at IS NULL OR next_run_at <= now`, и сортирует их по
`COALESCE(next_run_at, created_at)`. Поиски выполняются строго
последовательно; параллельных браузеров нет.

После успеха:

- `last_run_at` = время завершения;
- `last_status = success`;
- `last_error = NULL`;
- `next_run_at = завершение + interval_minutes`.

После ошибки:

- `last_run_at` = время завершения;
- `last_status = error`;
- `last_error` = описание ошибки;
- `next_run_at = завершение + interval_minutes`;
- автоматических повторов нет.

К `next_run_at` добавляется случайное отклонение в пределах
±`schedule_jitter_seconds` (настройка в «Экспериментальных»). `0` — ровно
`interval_minutes`; результат не раньше чем через 1 секунду после завершения.

### Блокировка

Файл `<db>.lock` (для production — `avito_hunter.lock`) защищает от второго
планировщика. На Windows используется `msvcrt.locking`, на POSIX —
`fcntl.flock`. Блокировка снимается ОС при аварийном завершении процесса; при
штатном выходе освобождается явно.

### Остановка

- `SchedulerManager.stop()` ждёт текущий сбор до `--timeout-seconds`
  (по умолчанию 180 с).
- Если сбор не завершился, завершается дерево процессов сборщика
  (`taskkill /T /F` на Windows, process group на POSIX).
- После остановки потока обновляется `scheduler_state` и освобождается lock.
- `scheduler.stop` удаляется при старте нового планировщика, поэтому старый
  stop-файл после аварии не блокирует запуск.
- Повторный `POST /api/scheduler/stop` идемпотентен.

### Устойчивость

- SQLite работает в WAL-режиме с `busy_timeout=30000`, поэтому чтение Web UI
  не блокирует запись сборщика.
- `scheduler_state` показывает `running`, `stopped` или `unknown`; при
  остановленном планировщике устаревший `current_search_id` не выдаётся как
  активный.
- При аварии runner очищает `current_search_id`, поиск помечается `error`.
- `maintenance.py` использует `manager.run_guard`, а не повторно захватывает
  `SchedulerLock`.
- `init_db()` выполняется один раз при старте приложения, а не на каждом
  HTTP-запросе.

## Каталог данных

`app_paths.py` — единственный источник путей. `app.py` разрешает их один раз и
передаёт `PathConfig` в `SchedulerManager` и `web_app.create_app()`.

Приоритет:

1. явные `--db`, `--log-file`, `--stop-file`, `--collector-log-file`,
   `--results-dir`, `--diagnostics-dir`;
2. `--data-dir`;
3. `AVITO_DATA_DIR`;
4. исторические пути в корне проекта.

`PathConfig` содержит `data_dir`, `db_path`, `backup_dir`, `logs_dir`,
`scheduler_log_path`, `collector_log_path`, `results_dir`, `diagnostics_dir`,
`stop_file`, `lock_file`. `ensure_directories()` создаёт структуру
`data/` только при явно заданном data-dir.

Scheduler передаёт сборщику `--results-dir` и `--diagnostics-dir`, пишет
`scheduler_collector.log` в `collector_log_path`, использует `stop_file` и
`lock_file` из конфигурации. Web UI читает тот же `scheduler_log_path`,
`results_dir` и `collector_log_path` в `/api/scheduler/log`,
`/api/browser/diagnostics` и maintenance.

Без `--data-dir`/`AVITO_DATA_DIR` пути совпадают с историческими: БД, логи,
`results/` и `backups/` в корне проекта.

## Прокси

Настройки прокси хранятся в `app_settings` (`proxy_list_text`, `proxy_mode`,
`proxy_selected`, `proxy_position`, `proxy_check_timeout_seconds`). Список
разбирает `proxy_manager.py`; он же проверяет прокси и пишет журнал
`proxy_events`.

Поток одного поискового цикла:

1. `Scheduler._run_one_inner()` читает настройки прокси.
2. `proxy_manager.build_attempts()` выбирает прокси по режиму:
   `direct`, `manual`, `auto`, `auto_wrap`.
3. Для каждой попытки `CollectorRunner` получает `proxy_index` и передаёт его
   в `public_search_probe.py` как `--proxy-index`.
4. Сборщик читает `proxy_list_text` из SQLite, берёт запись по индексу и
   передаёт `proxy` в `browser.new_context()`.
5. При ошибке прокси/транспорта или при 403/429/CAPTCHA Avito планировщик
   записывает событие и переходит к следующему прокси (не более одного раза
   на прокси за цикл).
6. После цикла `proxy_position` сдвигается для `auto`/`auto_wrap`.

Пароли и логины остаются только в `proxy_list_text`; в `proxy_events`,
`scheduler.log`, `scan_history` и Telegram попадает только
`scheme://host:port`.

## Планировщик и Telegram

После сбора и при пустой очереди планировщик вызывает
`telegram_notifier.process_outbox()`. Отправка последовательная, без
параллельных отправителей. Outbox содержит отдельную строку на каждый
активный профиль привязки; ошибка одного профиля не блокирует остальные.
При недоступности Telegram сбор завершается успешно, уведомление остаётся в
очереди.

Если включён автоматический AI-анализ, после сбора вызывается
`AutoAnalysisRunner.trigger()`. Анализ идёт в отдельном потоке и не блокирует
следующий сбор.

## Часовой пояс отображения

Единая политика времени реализована в `app_time.py`; остальные модули не
дублируют преобразования.

- **Внутренние моменты времени** (`first_seen_at`, `last_seen_at`, время
  сканов, `next_run_at`, outbox, `analyzed_at`) хранятся в UTC и
  преобразуются в `display_timezone` только при отображении.
- **Даты источника** (`published_at`) — это локальные дата и время Avito без
  часового пояса. Они интерпретируются в `display_timezone` в момент сбора и
  сохраняют настенное время: при смене настройки календарная дата и время не
  сдвигаются, меняется только смещение. Исходный текст хранится в
  `published_at_text`, неоднозначность фиксируется в
  `published_at_source`/`published_at_confidence`.
- **Относительные даты** («сегодня», «вчера», «3 дня назад») разрешаются по
  текущей дате в `display_timezone`, а не по часовому поясу ОС.
- Настройка `display_timezone` (по умолчанию `Europe/Moscow`) влияет на
  отображение в Web UI и на интерпретацию относительных дат.
- Преобразование выполняется один раз на сервере через `zoneinfo.ZoneInfo`;
  API возвращает ISO-8601 со смещением.
- Клиентский `fmtDate()` только форматирует уже преобразованную строку.
- Настройка не влияет на `next_run_at`, интервалы и сравнение времени
  Scheduler: они считаются в UTC.
- Сборщик — отдельный процесс — получает часовой пояс явно:
  `public_search_probe.py --timezone <IANA>`. Scheduler читает актуальное
  значение из SQLite перед каждым запуском, поэтому смена настройки
  применяется без перезапуска. Без флага сборщик читает `display_timezone`
  из базы, а при недоступной базе использует значение по умолчанию.
- Некорректное значение настройки не приводит к падению: используется
  значение по умолчанию, а в лог `avito_time` пишется одно предупреждение на
  каждое неверное значение.

## Авторизация

`auth.py` — пароль входа, сессии, CSRF и лимит попыток. `AuthMiddleware`
(Starlette) стоит перед всеми маршрутами и пропускает только `/health`,
`/static/*`, `/login`, `/setup` и `/api/auth/{status,login,setup}`.

- пароль: Argon2id, хеш в `secret_settings.auth_hash`, зашифрован ключом
  приложения;
- сессии: таблица `auth_sessions`, в базе только SHA-256 токена;
- cookie `ah_session`: HttpOnly, SameSite=Lax, Secure при HTTPS;
- CSRF: заголовок `X-CSRF-Token` для небезопасных методов;
- пока пароль не задан, приложение открывает только `/setup`.

`create_app(..., auth_required=False)` используется тестами, которые не
проверяют авторизацию; CLI этот флаг не передаёт.

## Web API (обзор)

Полный список обработчиков — в `web_app.py`. Основные группы:

| Группа | Endpoints |
|---|---|
| Страницы | `/`, `/searches`, `/listings`, `/listings/{id}`, `/scheduler`, `/history`, `/settings`, `/ai-profiles` |
| Статистика | `/api/stats` |
| Поиски | `/api/searches`, `/api/searches/{id}`, `/enable`, `/disable`, `/run` |
| Объявления | `/api/listings`, `/api/listings/{id}`, `/price-history`, `/status-history` |
| AI | `/api/settings/ai`, `/api/settings/ai/auto`, `/api/ai/profiles`, `/api/listings/{id}/ai-analysis`, `/api/ai/stats` |
| Telegram | `/api/settings/telegram`, `/api/telegram/profiles`, `/api/telegram/profiles/{id}`, `/stats`, `/check`, `/test`, `/api/telegram/status`, `/history`, `/outbox/{id}/history`, `/outbox/{id}/retry` |
| Планировщик | `/api/scheduler/status`, `/start`, `/stop`, `/queue`, `/log` |
| Обслуживание | `/api/maintenance/status`, `/prune`, `/cleanup`, `/api/settings/storage` |
| Перенос | `/api/backup/export`, `/inspect`, `/import`, `/events` |
| Браузер (эксперим.) | `/api/settings/browser`, `/api/browser/manual`, `/api/browser/diagnostics` |
| Прокси (NET-1) | `/api/settings/proxy`, `/parse`, `/check`, `/check-one`, `/events` |

Секреты (токены Telegram-профилей, API Key) никогда не возвращаются через
API: вместо значения передаётся только признак `configured`/`status`.

## Логи

| Файл | Кто пишет | Содержимое |
|---|---|---|
| `scheduler.log` | приложение или standalone-планировщик | запуск/остановка, очередь, сбор, ошибки, `next_run_at` |
| `scheduler_collector.log` | планировщик (stdout дочернего процесса) | сырой вывод `public_search_probe.py` |

Формат строки:

```text
YYYY-MM-DD HH:MM:SS+HHMM LEVEL [component] [run=...] [search=...] [source=...] message
```

- `run_id` — короткий идентификатор запуска, общий для планировщика и
  collector; все сообщения одного запуска содержат один `run_id`;
- `source` — `scheduler` или `manual`;
- уровень задаётся `AVITO_LOG_LEVEL` (`INFO` по умолчанию, `DEBUG` — подробная
  диагностика этапов);
- строки логов пишутся в часовом поясе ОС; Web UI при показе
  `/api/scheduler/log` переводит префикс времени в `display_timezone`; сам
  файл лога не переписывается.

Ротация описана в [MAINTENANCE.md](MAINTENANCE.md).

## Связанные документы

- [COLLECTOR.md](COLLECTOR.md) — сбор и разметка Avito.
- [AI.md](AI.md) — AI-провайдер, профили, анализ.
- [TELEGRAM.md](TELEGRAM.md) — профили, привязки, уведомления и outbox.
- [DATABASE.md](DATABASE.md) — схема SQLite.
- [SECURITY.md](SECURITY.md) — секреты.
- [MAINTENANCE.md](MAINTENANCE.md) — резервные копии и ротация.
- [TESTING.md](TESTING.md) — тесты.
- [DEVELOPMENT_HISTORY.md](DEVELOPMENT_HISTORY.md) — история этапов.
