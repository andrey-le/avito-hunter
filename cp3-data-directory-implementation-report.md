# CP-3: единый каталог данных Avito Hunter

Дата: 2026-12-04. Коммит-база: `4ebc124`.

## 1. Архитектура разрешения путей

Добавлен модуль `app_paths.py` — единственный источник путей приложения.

```text
app.py
  └─ app_paths.resolve_paths(...) -> PathConfig
       ├─ SchedulerManager
       │    ├─ Scheduler
       │    └─ CollectorRunner
       ├─ web_app.create_app(paths=...)
       └─ PublicationRunner
```

`PathConfig` содержит:

- `data_dir`;
- `db_path`;
- `backup_dir`;
- `logs_dir`;
- `scheduler_log_path`;
- `collector_log_path`;
- `results_dir`;
- `diagnostics_dir`;
- `stop_file`;
- `lock_file`.

`app_paths.resolve_paths()` разрешает относительные пути относительно текущего
рабочего каталога и возвращает абсолютные `Path`. `ensure_directories()`
создаёт `data_dir`, `backups/`, `logs/`, `results/`, `diagnostics/` только при
явно заданном data-dir.

Компоненты не вычисляют пути независимо:

- `app.py` разрешает конфигурацию один раз;
- `SchedulerManager` получает `collector_log_path`, `results_dir`,
  `diagnostics_dir`, `lock_path`;
- `Scheduler` передаёт их в `CollectorRunner` и в `collector_command`;
- `web_app.create_app(paths=...)` использует те же пути для
  `/api/scheduler/log`, `/api/browser/diagnostics`, maintenance;
- `maintenance` получает `results_dir`, `backups_dir`, `log_path`,
  `collector_log_path`, `lock_path`;
- `public_search_probe.py` получает `--results-dir` и `--diagnostics-dir` от
  планировщика.

## 2. Новые и изменённые файлы

### Новые

- `app_paths.py` — `PathConfig`, `resolve_paths`, `ensure_directories`.
- `tests/test_app_paths.py` — разрешение путей и приоритеты.
- `tests/test_data_dir.py` — интеграция, сохранность, maintenance, Web UI.
- `cp3-data-directory-implementation-report.md` — этот отчёт.

### Изменённые

- `app.py` — `--data-dir`, `AVITO_DATA_DIR`, новые path-параметры,
  передача `PathConfig`.
- `scheduler.py` — `--data-dir`, `--collector-log-file`, `--results-dir`,
  `--diagnostics-dir`; пути в `Scheduler`, `CollectorRunner`,
  `collector_command`, `_run_collector_impl`.
- `scheduler_manager.py` — `collector_log_path`, `results_dir`,
  `diagnostics_dir`, `lock_path`; передача в `Scheduler` и `CollectorRunner`.
- `web_app.py` — `paths` в `create_app`; scheduler log, results, diagnostics,
  backups, stop-file и maintenance из конфигурации.
- `tests/test_headless.py` — fake-функции принимают новые path-параметры.
- `README.md` — раздел «Каталог данных» и приоритеты.
- `docs/ARCHITECTURE.md` — `app_paths.py` и поток путей.
- `docs/DATABASE.md` — `--data-dir` и расположение БД.
- `docs/MAINTENANCE.md` — пути внутри data-dir.
- `docs/DEVELOPMENT_HISTORY.md` — этап CP-3.
- `docs/TESTING.md` — новые тесты.
- `AGENTS.md` — правило единого источника путей.

`public_search_probe.py`, `maintenance.py` и `avito_db.py` уже поддерживали
переданные пути; изменений в них не потребовалось.

## 3. Таблица приоритетов

| Приоритет | Источник | Пример |
|---|---|---|
| 1 | Явные path-параметры | `--db`, `--log-file`, `--stop-file`, `--collector-log-file`, `--results-dir`, `--diagnostics-dir` |
| 2 | `--data-dir` | `python app.py --data-dir ./data` |
| 3 | `AVITO_DATA_DIR` | `AVITO_DATA_DIR=/data python app.py` |
| 4 | Исторические пути | корень проекта |

Правила:

- `--data-dir` имеет приоритет над `AVITO_DATA_DIR`;
- явный `--db` имеет приоритет над `data_dir/avito_hunter.db`;
- явный `--log-file` имеет приоритет над `data_dir/logs/scheduler.log`;
- явный `--collector-log-file` имеет приоритет над
  `data_dir/logs/scheduler_collector.log`;
- явный `--results-dir` имеет приоритет над `data_dir/results`;
- явный `--diagnostics-dir` имеет приоритет над `data_dir/diagnostics`;
- явный `--stop-file` имеет приоритет над `data_dir/scheduler.stop`;
- `lock_file` всегда вычисляется от `db_path` (`<db>.lock`), поэтому при
  явном `--db` lock лежит рядом с базой;
- `backup_dir` вычисляется от `db_path` (`<db-parent>/backups`), поэтому при
  явном `--db` backups лежат рядом с базой.

## 4. Поведение без `--data-dir`

Без новых параметров поведение не изменилось:

| Данные | Путь |
|---|---|
| БД | `<project>/avito_hunter.db` |
| backups | `<project>/backups/` |
| scheduler.log | `<project>/scheduler.log` |
| scheduler_collector.log | `<project>/scheduler_collector.log` |
| results | `<project>/results/` |
| diagnostics | `<project>/results/diagnostics/` |
| stop | `<project>/scheduler.stop` |
| lock | `<project>/avito_hunter.lock` |

Существующие `--db`, `--log-file`, `--stop-file` работают как раньше.
Автоматического переноса данных нет.

## 5. Поведение с `--data-dir`

```text
data/
├── avito_hunter.db
├── backups/
├── logs/
│   ├── scheduler.log
│   └── scheduler_collector.log
├── results/
├── diagnostics/
├── scheduler.stop
└── avito_hunter.lock
```

- `app.py` создаёт каталоги до первой записи.
- `SchedulerManager` использует `data/logs/scheduler_collector.log`,
  `data/results`, `data/diagnostics`, `data/scheduler.stop`,
  `data/avito_hunter.lock`.
- `collector_command` передаёт сборщику `--results-dir data/results` и
  `--diagnostics-dir data/diagnostics`.
- `manual_state.json` сохраняется в `data/results/manual_state.json`.
- `web_app` читает `data/logs/scheduler.log`, `data/results/page_1.json`,
  `data/results`, `data/backups`.
- `maintenance` чистит `data/results` и `data/backups`, не выходя за них.
- `PublicationRunner` использует `data/avito_hunter.db`.

Пример:

```bash
python app.py --data-dir ./data
```

или:

```bash
AVITO_DATA_DIR=/data python app.py
```

## 6. Результаты тестирования

Новые тесты:

- `tests/test_app_paths.py` — 33/33;
- `tests/test_data_dir.py` — 48/48.

Полный набор: **68 файлов, 3274 проверки, 0 ошибок**.

Ключевые регрессии:

- `test_scheduler.py` — 38/38;
- `test_scheduler_manager.py` — 38/38;
- `test_app_lifecycle.py` — 45/45;
- `test_headless.py` — 39/39;
- `test_web.py` — 69/69;
- `test_ui_pages.py` — 76/76;
- `test_settings_page.py` — 79/79;
- `test_maintenance.py` — 83/83;
- `test_storage_maintenance.py` — 87/87;
- `test_browser_experimental.py` — 94/94;
- `test_proxy_collector.py` — 15/15;
- `test_proxy_switching.py` — 33/33;
- `test_publication_queue.py` — 18/18;
- `test_detail_publication.py` — 16/16;
- `test_db.py` — 42/42;
- `test_search_db.py` — 78/78;
- `test_ai_auto.py` — 118/118;
- `test_ui_stage8.py` — 30/30;
- `test_first_seen_display.py` — 30/30;
- `test_timezone.py` — 84/84.

## 7. Проверка отсутствия записей за пределами data-dir

- `test_data_dir.py` проверяет, что все пути `PathConfig` находятся внутри
  data-dir.
- `test_data_dir.py` создаёт `keep.txt` вне `results/` и проверяет, что
  `run_storage_maintenance` его не удаляет.
- `maintenance.prune_results` удаляет только файлы, совпадающие с шаблонами
  артефактов сборщика (`page_*.html`, `page_*.png`, `page_*.json`,
  `announcements.json`, `report.json`, diagnostics).
- `maintenance.prune_backups` удаляет только управляемые копии
  `<db>_YYYYmmdd_HHMMSS*.db`; ручные копии с суффиксами не трогает.
- Ручной запуск `python app.py --data-dir .tmp/cp3data --no-scheduler`
  создал структуру в `.tmp/cp3data`; mtime production-базы в корне проекта
  не изменился.
- Явные path-параметры могут указывать вне data-dir — это осознанный выбор
  пользователя; maintenance использует именно переданные каталоги.

## 8. Сохранность базы, настроек, секретов и прокси

`test_data_dir.py`:

1. Создаёт временный data-dir.
2. Записывает `display_timezone=Asia/Yekaterinburg`.
3. Записывает прокси `http://proxy.example.com:8080` (plain text, как принято).
4. Записывает Telegram bot name/chat ID/token.
5. Записывает AI provider и API Key.
6. Импортирует тестовое объявление.
7. Закрывает соединение и открывает его снова по тому же `db_path`.
8. Проверяет timezone, прокси, Telegram, AI, оба секрета и объявление.

Все проверки прошли. `secret_store.py` не изменялся: AES-256-GCM + PBKDF2,
без DPAPI. Формат прокси не изменялся, шифрование прокси не добавлялось.

## 9. Известные ограничения и оставшиеся задачи

### CP-4

- Относительные даты (`сегодня`, `вчера`, `3 дня назад`) по-прежнему
  интерпретируются в TZ процесса сборщика, а не в `display_timezone`.
  В Docker с UTC это может смещать `published_at`. Это отдельная задача
  CP-4, в CP-3 не менялась.

### CP-5

- Dockerfile, `docker-compose.yml`, `.dockerignore` не создавались.
- Нужны non-root пользователь, `--host 0.0.0.0`, `--no-sandbox`/sandbox,
  `shm_size`, healthcheck, `STOPSIGNAL`, `stop_grace_period`.
- Нужны volumes для data-dir и документация Docker/ARM64/Banana Pi.
- ARM64 и Banana Pi R4 не проверялись реально.

### Ограничения CP-3

- Автоматического переноса существующих данных нет: при новом `--data-dir`
  создаётся новая база, старые файлы не копируются и не удаляются.
- При явном `--db` backups и lock следуют за базой, а не за data-dir.
- `--data-dir` не меняет bind-адрес Web UI; для Docker по-прежнему нужен
  `--host 0.0.0.0`.
- `--data-dir` не меняет TZ процесса; для контейнера нужен `TZ` или CP-4.

## 10. Итог

- Все компоненты используют `app_paths.PathConfig`.
- При `--data-dir` все изменяемые данные размещаются в его структуре.
- Скрытой записи в корень проекта при data-dir нет.
- Scheduler, CollectorRunner и Web UI используют одну конфигурацию.
- Maintenance работает с теми же каталогами.
- Существующие CLI-параметры сохранены.
- Запуск без новых параметров не меняет расположение данных.
- Секреты, настройки и прокси сохраняются после перезапуска.
- Новые тесты проходят.
- Полный набор: **68 файлов, 3274 проверки, 0 ошибок**.

Полный путь к отчёту:
`F:\MyProjects\default-workspace\avito-public-search-probe\cp3-data-directory-implementation-report.md`.
