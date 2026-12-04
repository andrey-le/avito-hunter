# Повторный аудит Avito Hunter: Docker и кроссплатформенность

Дата аудита: 2026-12-04. Коммит: `4ebc124`.

Среда аудита: Windows, Python 3.13.7, проект запускался из `.venv`,
Playwright Chromium, FastAPI 0.165.1, uvicorn 0.55.0, httpx 0.29.0,
cryptography 50.0.2.

Методика:

- чтение кода и конфигурации;
- статические проверки (`py_compile`, `pip check`, поиск путей и
  платформенных API);
- запуск приложения и тестов на Windows;
- анализ веток POSIX/ARM64/Docker по коду и по составу пакетов Playwright.

Ограничения аудита:

- Linux, macOS, Docker x86_64, Docker ARM64 и Banana Pi R4 **не запускались**;
- реальные запросы к Avito, Telegram и AI-провайдерам не выполнялись;
- исходный код, зависимости, база и настройки не изменялись;
- Dockerfile, compose и `.dockerignore` не создавались.

## A. Общий вывод

| Платформа | Статус | Основные препятствия |
|---|---|---|
| Windows | готово | Подтверждено запуском приложения и тестами. Устранён `EPERM` при `%TEMP%` через fallback `.tmp`. Остаётся особенность pip-кэша, описанная в README. |
| Linux x86_64 | не подтверждено | По коду Windows-only блокеров нет. Нужны `python -m playwright install --with-deps chromium` и системные библиотеки Chromium. Реальный запуск не выполнялся. |
| macOS Intel | не подтверждено | По коду блокеров нет: Playwright Chromium, wheels `cryptography`, `tzdata`. Реальный запуск не выполнялся. |
| macOS Apple Silicon | не подтверждено | Playwright содержит `mac-arm64` Chromium; wheels `cryptography` для arm64. Реальный запуск не выполнялся. |
| Docker Linux x86_64 | требует доработки | Нет Dockerfile/compose. По умолчанию Web UI слушает `127.0.0.1`. Пути `scheduler_collector.log` и `results/` не выводятся в data-каталог. Нужны volumes, non-root/`--no-sandbox`, healthcheck, документация. |
| Docker Linux ARM64 | требует доработки | То же, что x86_64, плюс нет подтверждённого запуска. Playwright содержит `linux-arm64` Chromium и deps для Debian/Ubuntu arm64. |
| Banana Pi R4 / OpenWrt | не подтверждено | Docker на OpenWrt не является стандартным сценарием; 4 ГБ RAM, ограниченный eMMC/overlay, требования к cgroups/namespaces и ядру. Реальный запуск не выполнялся. |

Краткий вывод: приложение уже хорошо подготовлено к Windows/Linux/macOS на
уровне кода, но **Docker-готовность требует доработки** в части путей данных,
bind-адреса и конфигурации контейнера. ARM64-артефакты Playwright существуют,
но фактическая работа на ARM64 и Banana Pi R4 не подтверждена.

## B. Найденные проблемы

### Сводная таблица

| ID | Серьёзность | Область | Файл / место | Проблема |
|---|---|---|---|---|
| NET-AUD-01 | высокая | Docker | `web_app.py:45`, `app.py:46` | Web UI по умолчанию слушает `127.0.0.1`, из контейнера наружу недоступен |
| NET-AUD-02 | высокая | Docker | `scheduler.py:34`, `_run_collector_impl` | `scheduler_collector.log` жёстко привязан к корню проекта |
| NET-AUD-03 | высокая | Docker | `public_search_probe.py:1987`, `scheduler.collector_command` | `results/` не выводится в data-каталог; scheduler не передаёт `--results-dir` |
| NET-AUD-04 | средняя | Docker | `web_app.py:42`, `app.py` | `web_app.SCHEDULER_LOG` не обновляется при `--log-file` |
| NET-AUD-05 | высокая | Docker | `public_search_probe.py:1685` | Chromium в контейнере от root требует `--no-sandbox`; автоматически не добавляется |
| NET-AUD-06 | средняя | Docker/Linux | `public_search_probe.py:1456`, `1766`, `1913` | Относительные даты парсятся в TZ контейнера, а не в `display_timezone` |
| NET-AUD-07 | средняя | Docker | `web_app.py:355`, `1680`, `1703`, `1714` | Диагностика и обслуживание предполагают `results/` рядом с БД |
| NET-AUD-08 | средняя | Docker | `scheduler.py:33`, `35` | `scheduler.log`/`scheduler.stop` по умолчанию в корне проекта; stop-file обновляется, log — нет |
| NET-AUD-09 | низкая | Docker | `public_search_probe.py:310` | Fallback `.tmp` тоже в корне проекта; при read-only rootfs не сработает |
| NET-AUD-10 | средняя | Тесты/CI | `tests/test_*.py` | UI-тесты используют фиксированные порты; полный набор нельзя запускать параллельно |
| NET-AUD-11 | низкая | Тесты | `tests/test_browser_experimental.py:155`, `tests/test_headless.py:89` | Windows-стиль путей `C:/tmp/...`, `C:/chrome.exe` в тестах |
| NET-AUD-12 | средняя | Windows/тесты | `.venv`, `%TEMP%` | Python из `.venv` не может писать в `%TEMP%`; тестам нужен `TEMP`/`TMP` в `.tmp` |
| NET-AUD-13 | средняя | Документация | `README.md`, `docs/` | Нет Docker-раздела, volumes, `--host 0.0.0.0`, ARM64/Banana Pi, обновления контейнера |
| NET-AUD-14 | средняя | Docker | `requirements.txt` | Alpine/musl не подходит: Chromium Playwright не поддерживает musl, `cryptography` может требовать сборки |
| NET-AUD-15 | неизвестно | ARM64 | Playwright, Docker | ARM64-артефакты есть, но реальный запуск не подтверждён |
| NET-AUD-16 | неизвестно | Banana Pi | OpenWrt, Docker | Docker на OpenWrt, 4 ГБ RAM и ограниченный диск не проверены |

### NET-AUD-01. Web UI слушает только localhost

- Серьёзность: высокая (Docker).
- Место: `web_app.py:45` (`HOST = "127.0.0.1"`), `app.py:46`
  (`--host` default `web_app.HOST`).
- Описание: по умолчанию uvicorn слушает `127.0.0.1`. В контейнере это
  означает, что порт доступен только внутри контейнера.
- Платформы: Docker x86_64, Docker ARM64, Banana Pi R4.
- Последствия: Web UI недоступен с хоста даже при `-p 8000:8000`.
- Решение: в Docker CMD/переменной окружения передавать
  `--host 0.0.0.0`; документировать. Не менять локальный default.

### NET-AUD-02. `scheduler_collector.log` жёстко в корне проекта

- Серьёзность: высокая (Docker).
- Место: `scheduler.py:34`
  (`COLLECTOR_LOG_PATH = PROJECT_ROOT / "scheduler_collector.log"`),
  `scheduler._run_collector_impl()` (`rotate_log_file(COLLECTOR_LOG_PATH, ...)`).
- Описание: путь коллекторского лога не выводится ни через `app.py`, ни через
  `scheduler.py`. `--log-file` меняет только `scheduler.log`.
- Платформы: Docker, read-only rootfs, нестандартный `--db`.
- Последствия: лог пишется в слой образа, теряется при пересоздании
  контейнера; при read-only rootfs сбор падает или лог не пишется.
- Решение: добавить `--collector-log-file` (или выводить из data-каталога),
  передавать его в `rotate_log_file` и в maintenance/status.

### NET-AUD-03. `results/` не выводится в data-каталог

- Серьёзность: высокая (Docker).
- Место: `public_search_probe.py:1987` (`--results-dir` default
  `PROJECT_ROOT / "results"`), `scheduler.collector_command()` (не передаёт
  `--results-dir`), `web_app.api_refresh_listing_publication()` (не передаёт
  `--results-dir`).
- Описание: сборщик умеет `--results-dir`, но планировщик и API его не
  передают. По умолчанию результаты остаются в корне проекта.
- Платформы: Docker, нестандартный `--db`, read-only rootfs.
- Последствия: HTML/PNG/JSON и `manual_state.json` не попадают в volume;
  диагностика теряется; при read-only rootfs сбор не может сохранить
  артефакты.
- Решение: ввести единый data-каталог (например, `--data-dir` или
  `AVITO_DATA_DIR`), передавать `--results-dir` в `collector_command` и в
  `api_refresh_listing_publication`, использовать его в
  `api_browser_diagnostics` и maintenance.

### NET-AUD-04. `web_app.SCHEDULER_LOG` не обновляется при `--log-file`

- Серьёзность: средняя (Docker/кастомные пути).
- Место: `web_app.py:42` (`SCHEDULER_LOG = ROOT / "scheduler.log"`),
  `app.py` обновляет только `web_app.STOP_FILE`.
- Описание: `--log-file` меняет путь логгера, но `/api/scheduler/log` и
  maintenance продолжают читать `ROOT/scheduler.log`.
- Платформы: Docker, любой запуск с `--log-file`.
- Последствия: Web UI показывает не тот лог; maintenance считает размер не
  того файла.
- Решение: в `app.py` устанавливать `web_app.SCHEDULER_LOG = log_path` или
  передавать `log_path` в `create_app()`.

### NET-AUD-05. Chromium в Docker и sandbox

- Серьёзность: высокая (Docker).
- Место: `public_search_probe.py:1685` (`browser_launch_kwargs`).
- Описание: на Linux добавляется `--disable-dev-shm-usage`, но не
  `--no-sandbox`. Chromium от root в контейнере обычно не стартует без
  `--no-sandbox` или без дополнительных capabilities.
- Платформы: Docker x86_64/ARM64, особенно root-контейнер.
- Последствия: `BrowserType.launch` падает, все поиски получают error.
- Решение: запускать контейнер non-root (UID 1000) и/или передавать
  `AVITO_BROWSER_ARGS=--no-sandbox`; документировать компромисс безопасности.
  Не добавлять `--no-sandbox` по умолчанию для обычного запуска.

### NET-AUD-06. Относительные даты и часовой пояс контейнера

- Серьёзность: средняя (Docker/Linux).
- Место: `public_search_probe.py:1456`
  (`reference = datetime.now().astimezone()`), `1766`, `1913`
  (`datetime.now().astimezone()` в detail fetch).
- Описание: «сегодня», «вчера», «3 дня назад» парсятся в локальной TZ
  процесса. В Docker по умолчанию это UTC, а `display_timezone` может быть
  `Europe/Moscow`.
- Платформы: Docker, Linux-сервер с UTC, любой контейнер без `TZ`.
- Последствия: `published_at` для относительных дат может отличаться на
  несколько часов от ожидаемого пользователем; дата может сместиться на
  сутки около полуночи.
- Решение: использовать `display_timezone` из БД как reference в сборщике
  или явно задавать `TZ` в контейнере; добавить тест «UTC-контейнер +
  Europe/Moscow».

### NET-AUD-07. Диагностика и maintenance предполагают `results/` рядом с БД

- Серьёзность: средняя (Docker/кастомные пути).
- Место: `web_app.py:355` (lifespan maintenance),
  `web_app.py:1680` (`api_browser_diagnostics`),
  `web_app.py:1703`, `1714` (`api_maintenance_status/prune`).
- Описание: пути `resolved_db.parent / "results"` и
  `scheduler_module.COLLECTOR_LOG_PATH` не учитывают возможный
  `--results-dir`/`--collector-log-file`.
- Платформы: Docker, нестандартный `--db`.
- Последствия: диагностика не находится, maintenance чистит не тот каталог,
  статистика хранения неверна.
- Решение: единый источник путей (data-каталог) и передача его в
  `create_app()`/maintenance.

### NET-AUD-08. `scheduler.log`/`scheduler.stop` по умолчанию в корне проекта

- Серьёзность: средняя (Docker).
- Место: `scheduler.py:33` (`DEFAULT_LOG_PATH`), `35`
  (`DEFAULT_STOP_FILE`), `app.py` (`--log-file`, `--stop-file`).
- Описание: `--stop-file` обновляет `web_app.STOP_FILE`, а `--log-file` —
  нет (см. NET-AUD-04). В Docker оба файла должны быть в volume.
- Платформы: Docker.
- Последствия: stop-файл и лог могут оказаться вне volume; stop-файл в
  read-only rootfs не создастся.
- Решение: data-каталог для логов и stop-файла; обновлять
  `web_app.SCHEDULER_LOG`.

### NET-AUD-09. Fallback `.tmp` в корне проекта

- Серьёзность: низкая (Docker).
- Место: `public_search_probe.py:310` (`ensure_writable_temp_dir`).
- Описание: если `%TEMP%` недоступен, используется `PROJECT_ROOT / ".tmp"`.
  В Docker `/tmp` обычно writable, поэтому fallback не срабатывает; но при
  read-only rootfs и недоступном `/tmp` он тоже не сработает.
- Платформы: Docker с read-only rootfs.
- Последствия: Playwright не сможет создать temp-каталог.
- Решение: использовать `tempfile.gettempdir()`/`/tmp` или data-каталог;
  в Docker монтировать tmpfs `/tmp`.

### NET-AUD-10. Тесты и фиксированные порты

- Серьёзность: средняя (CI/Docker).
- Место: `tests/test_*_ui.py`, `test_*_web.py` — фиксированные порты
  (например, 8784, 8791, 8792).
- Описание: UI-тесты поднимают локальный uvicorn на фиксированных портах.
  Параллельный запуск полного набора приведёт к конфликту.
- Платформы: все.
- Последствия: нестабильные падения в CI при параллельном запуске.
- Решение: запускать последовательно (уже описано в `docs/TESTING.md`);
  в будущем — свободный порт через `socket`/`port=0`.

### NET-AUD-11. Windows-стиль путей в тестах

- Серьёзность: низкая.
- Место: `tests/test_browser_experimental.py:155`
  (`Path("C:/tmp/avito_hunter.db")`), `tests/test_headless.py:89`
  (`"C:/chrome.exe"`).
- Описание: пути используются только для проверки строк команд, не для
  файлового доступа. На Linux `Path("C:/tmp/...")` — относительный путь с
  двоеточием, но тест не открывает файл.
- Платформы: Linux/macOS (стилистически), фактического падения нет.
- Последствия: путаница при чтении тестов; риск, если позже начнут
  открывать файл.
- Решение: заменить на `tmp_path`/`Path("/tmp/...")` или явно пометить как
  строковый fixture.

### NET-AUD-12. `.venv` и `%TEMP%` на Windows

- Серьёзность: средняя (Windows/CI).
- Место: `.venv`, `%TEMP%`; `public_search_probe.ensure_writable_temp_dir`.
- Описание: Python из `.venv` в этой конфигурации не может писать в
  `C:\Users\<user>\AppData\Local\Temp`; Playwright падает с
  `EPERM ... mkdtemp`. Приложение уже получило fallback `.tmp`, но тесты
  используют `tempfile.TemporaryDirectory` и требуют `TEMP`/`TMP` в
  writable-каталог.
- Платформы: Windows.
- Последствия: UI-тесты падают без `TEMP=.tmp`; приложение — нет (fallback).
- Решение: в тестовом раннере выставлять `TEMP`/`TMP` в `.tmp`; в README
  описать симптом и fallback.

### NET-AUD-13. Документация не покрывает Docker и ARM64

- Серьёзность: средняя.
- Место: `README.md` (разделы установки), `docs/` (нет Docker-документа).
- Описание: README описывает Windows/Linux/macOS, первый запуск, данные и
  backup, но не описывает Docker, volumes, `--host 0.0.0.0`, обновление
  контейнера, ARM64 и Banana Pi R4.
- Платформы: Docker, ARM64.
- Последствия: пользователь не сможет корректно запустить контейнер без
  самостоятельного исследования.
- Решение: добавить `docs/DOCKER.md` и короткий раздел в README; не
  переписывать существующие инструкции.

### NET-AUD-14. Alpine/musl и `cryptography`

- Серьёзность: средняя (Docker).
- Место: `requirements.txt`, выбор базового образа.
- Описание: Playwright Chromium не поддерживает Alpine/musl; `cryptography`
  на musl может требовать сборки (Rust). Это делает Alpine плохим выбором.
- Платформы: Docker.
- Последствия: долгая сборка, возможные ошибки установки Chromium.
- Решение: использовать `python:3.13-slim-bookworm` (Debian) или
  `python:3.13-slim-trixie`; не Alpine.

### NET-AUD-15. ARM64 не подтверждён

- Серьёзность: неизвестно.
- Место: Playwright `coreBundle.js` содержит `linux-arm64` Chromium и deps
  для `debian12-arm64`, `debian13-arm64`, `ubuntu22.04-arm64`,
  `ubuntu24.04-arm64`; `cryptography` имеет arm64 wheels.
- Описание: артефакты и пакеты существуют, но реальный запуск на ARM64 не
  выполнялся.
- Платформы: Docker ARM64, Banana Pi R4.
- Последствия: нельзя гарантировать работу без проверки.
- Решение: собрать и запустить на ARM64 Linux; проверить Chromium, SQLite,
  память и диск.

### NET-AUD-16. Banana Pi R4 / OpenWrt

- Серьёзность: неизвестно.
- Место: платформа.
- Описание: Docker на OpenWrt не является стандартным сценарием; нужны
  cgroups, namespaces, overlayfs, достаточный диск. 4 ГБ RAM и eMMC/overlay
  могут быть ограничены.
- Платформы: Banana Pi R4.
- Последствия: возможны отказы Docker daemon, нехватка RAM/диска,
  медленный Chromium.
- Решение: отдельный этап проверки на целевом устройстве; при
  необходимости — внешний SSD и ограничение `shm_size`/`mem_limit`.

## C. Уже реализованные механизмы

### CP-1: кроссплатформенность

- `pathlib.Path` и `PROJECT_ROOT`/`ROOT` вместо жёстких Windows-путей.
- `SchedulerLock`: `msvcrt.locking` на Windows, `fcntl.flock` на POSIX.
- `terminate_process_tree`: `taskkill /T /F` на Windows, `killpg` на POSIX.
- `_popen_kwargs`: `CREATE_NEW_PROCESS_GROUP` на Windows,
  `start_new_session=True` на POSIX.
- `_WindowsJob` — best-effort Job Object на Windows.
- `configure_stdout()` — UTF-8 stdout/stderr.
- `find_browser()`: Windows autodiscovery, POSIX — bundled Playwright
  Chromium.
- `visible_mode_supported()`: `DISPLAY`/`WAYLAND_DISPLAY` на Linux.
- `--with-deps` для Linux и macOS Gatekeeper в README.
- `--show-browser` и headless по умолчанию.

### CP-2: хранение и ротация

- `SafeRotatingFileHandler` для `scheduler.log`.
- `rotate_log_file` для `scheduler_collector.log`.
- `prune_results` и `prune_backups`.
- `storage_*` настройки.
- `maintenance.run_storage_maintenance` при старте и вручную.

### CP-2.1: управление хранением из Web UI

- `/api/settings/storage`, `/api/maintenance/status`, `/prune`, `/cleanup`.
- UI «Хранение и ротация» и «Обслуживание базы».

### Дополнительно уже сделано

- `secret_store.py`: AES-256-GCM + PBKDF2, без DPAPI и без привязки к
  Windows-профилю.
- `avito_db.connect()`: WAL, `busy_timeout=30000`, `foreign_keys=ON`.
- `maintenance.create_backup()`: SQLite Backup API, `integrity_check`,
  `journal_mode=DELETE`.
- `app.py`: единая точка входа, `SchedulerManager`, graceful shutdown.
- `CollectorRunner`: управляемый дочерний процесс, завершение дерева.
- `public_search_probe.py`: `--disable-dev-shm-usage` на Linux.
- `ensure_writable_temp_dir()`: fallback `.tmp` при недоступном `%TEMP%`.
- `proxy_manager.py`: прокси, SOCKS5 hard timeout, журнал без credentials.
- `httpx[socks]` в `requirements.txt`.
- `--db`, `--log-file`, `--stop-file`, `--host`, `--port` в `app.py`.
- `--results-dir`/`--diagnostics-dir` в сборщике (но не проброшены из
  планировщика — см. NET-AUD-03).

## D. План исправлений

### Этап 1. Единый data-каталог и пути

Цель: все изменяемые данные (БД, backups, logs, results, stop/lock/manual)
живут в одном каталоге, который можно смонтировать как volume.

Файлы:

- `app.py` — `--data-dir`/`AVITO_DATA_DIR`, вычисление путей;
- `scheduler.py` — `--collector-log-file`, `--results-dir`, передача в
  `collector_command`;
- `web_app.py` — `SCHEDULER_LOG`, `results_dir`, `collector_log_path` из
  конфигурации;
- `public_search_probe.py` — использовать переданные пути;
- `maintenance.py` — принимать paths из конфигурации;
- `avito_db.py` — при необходимости `DEFAULT_DB_PATH` из data-каталога.

Ожидаемый результат: `--db /data/avito_hunter.db` автоматически даёт
`/data/backups`, `/data/results`, `/data/scheduler.log`,
`/data/scheduler_collector.log`, `/data/scheduler.stop`,
`/data/avito_hunter.lock`.

Тесты: запуск с `--db` во временном каталоге; проверка, что все артефакты
создаются рядом; `api_browser_diagnostics` и maintenance видят те же пути.

Зависимости: нет.

### Этап 2. Docker bind и runtime

Цель: контейнер доступен снаружи и корректно работает с Chromium.

Файлы:

- `README.md`, новый `docs/DOCKER.md`;
- Dockerfile/compose (создавать на следующем этапе, не сейчас).

Ожидаемый результат: `--host 0.0.0.0`, non-root UID 1000,
`AVITO_BROWSER_ARGS=--no-sandbox` (или non-root + sandbox), `shm_size`,
healthcheck, `STOPSIGNAL SIGTERM`, `stop_grace_period`.

Тесты: `curl /api/stats` из контейнера и с хоста; запуск с `--host
0.0.0.0`; проверка, что локальный `python app.py` по-прежнему слушает
`127.0.0.1`.

Зависимости: этап 1 для путей.

### Этап 3. Часовой пояс сборщика

Цель: относительные даты в Docker не зависят от TZ контейнера.

Файлы:

- `public_search_probe.py` — reference из `display_timezone`;
- `avito_db.py` — helper для TZ;
- тесты.

Ожидаемый результат: `TZ=UTC` + `display_timezone=Europe/Moscow` даёт те же
`published_at`, что и запуск в Москве.

Тесты: unit-тест `parse_published_at` с reference из `ZoneInfo`; интеграционный
тест с временной БД.

Зависимости: нет.

### Этап 4. Docker-образ и ARM64

Цель: воспроизводимая сборка x86_64/ARM64.

Файлы:

- `Dockerfile`, `.dockerignore`, `docker-compose.yml` (следующий этап);
- `docs/DOCKER.md`.

Ожидаемый результат: `python:3.13-slim-bookworm`,
`playwright install --with-deps chromium`, non-root, `/data` volume,
healthcheck.

Тесты: `docker build` x86_64/ARM64; `docker run` с volume; проверка
`/api/stats`, SQLite, Chromium.

Зависимости: этапы 1–3.

### Этап 5. Тесты и CI

Цель: тесты запускаются на Windows/Linux/macOS и в headless Linux.

Файлы:

- `tests/*` — `TEMP`/`TMP`, `tmp_path`, свободные порты;
- `docs/TESTING.md`.

Ожидаемый результат: полный набор последовательно; UI-тесты не конфликтуют
по портам; Windows temp issue обходится.

Тесты: полный набор на Windows; выборочно на Linux/macOS.

Зависимости: нет.

### Этап 6. Документация

Цель: пользователь понимает установку, Docker, volumes, обновление,
восстановление.

Файлы:

- `README.md` — короткий Docker-раздел;
- `docs/DOCKER.md` — Dockerfile/compose, volumes, healthcheck, ARM64,
  Banana Pi;
- `docs/MAINTENANCE.md` — backup/restore в контейнере.

Ожидаемый результат: инструкции для Windows/Linux/macOS/Docker/ARM64.

Зависимости: этапы 1–4.

### Этап 7. Фактическая проверка платформ

Цель: заменить «не подтверждено» на реальные результаты.

- Linux x86_64: запуск `python app.py`, полный набор тестов.
- macOS Intel/Apple Silicon: запуск, UI-тесты.
- Docker x86_64: build/run, volume, restart, stop.
- Docker ARM64: build/run на ARM64 Linux.
- Banana Pi R4: Docker на OpenWrt, RAM/disk/CPU.

Зависимости: этапы 1–6.

## E. Рекомендуемая Docker-архитектура

### x86_64

```dockerfile
FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    AVITO_DATA_DIR=/data

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --upgrade pip \
 && python -m pip install -r requirements.txt \
 && python -m playwright install --with-deps chromium

COPY . .

RUN useradd --create-home --uid 1000 app \
 && mkdir -p /data /ms-playwright \
 && chown -R app:app /app /data /ms-playwright

USER app

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/stats', timeout=5)"

STOPSIGNAL SIGTERM

CMD ["python", "app.py", "--host", "0.0.0.0", \
     "--db", "/data/avito_hunter.db", \
     "--log-file", "/data/scheduler.log", \
     "--stop-file", "/data/scheduler.stop"]
```

Примечание: после этапа 1 добавить `--collector-log-file
/data/scheduler_collector.log` и `--results-dir /data/results`; до этапа 1
эти пути останутся в `/app`, поэтому нужен либо volume на `/app/results` и
`/app/scheduler_collector.log`, либо временный workaround.

`docker-compose.yml`:

```yaml
services:
  avito-hunter:
    build: .
    ports:
      - "8000:8000"
    volumes:
      - ./data:/data
    environment:
      TZ: Europe/Moscow
      # Для root-контейнера; лучше non-root + sandbox:
      # AVITO_BROWSER_ARGS: "--no-sandbox"
    shm_size: "1gb"
    restart: unless-stopped
    stop_grace_period: 5m
```

`shm_size` важен для Chromium; `stop_grace_period` больше
`--timeout-seconds` (180 с) и manual timeout (600 с), если включён видимый
режим.

### ARM64

Тот же Dockerfile, сборка:

```bash
docker buildx build --platform linux/arm64 -t avito-hunter:arm64 .
```

Playwright содержит `linux-arm64` Chromium и deps для Debian/Ubuntu arm64;
`cryptography` имеет arm64 wheels. Проверить:

- `python -m playwright install --with-deps chromium` на arm64;
- запуск Chromium headless;
- SQLite WAL на arm64;
- RAM/диск.

### Banana Pi R4 / OpenWrt

- Docker на OpenWrt — отдельный сценарий, не стандартный; проверить
  `dockerd`, cgroups, namespaces, overlayfs.
- 4 ГБ RAM: ограничить `mem_limit` (например, 3g), `shm_size: 512mb`.
- Диск: Chromium + Python + Playwright ~500–800 МБ; данные — на внешний
  SSD/eMMC.
- При нехватке RAM уменьшить `--timeout-seconds`, не включать видимый
  режим, не запускать параллельные сборы.
- Статус: не подтверждено.

## F. Матрица фактической проверки

| Проверка | Метод | Результат |
|---|---|---|
| Windows: запуск `python app.py` | реальный запуск | подтверждено |
| Windows: сбор объявлений | реальный запуск, `scheduler.log` | подтверждено (поиски 4 и 7, 50 и 22 карточки) |
| Windows: Playwright headless | тесты, реальный запуск | подтверждено |
| Windows: видимый Chromium | реальный запуск после temp fallback | подтверждено |
| Windows: полный набор тестов | 66 файлов, последовательно | 65/66 сразу; `test_timezone.py` 81/84 → исправлен до 84/84 |
| Windows: SQLite WAL/backup | тесты | подтверждено |
| Windows: секреты AES-GCM | тесты | подтверждено |
| Windows: прокси/SOCKS5 | тесты, API | подтверждено |
| Windows: temp fallback | тест, реальный запуск | подтверждено |
| Linux x86_64: запуск | не выполнялся | не подтверждено |
| Linux x86_64: Playwright `--with-deps` | анализ кода/документации | только анализ |
| macOS Intel: запуск | не выполнялся | не подтверждено |
| macOS Apple Silicon: запуск | не выполнялся | не подтверждено |
| Docker x86_64: build/run | не выполнялся | не подтверждено |
| Docker ARM64: build/run | не выполнялся | не подтверждено |
| Banana Pi R4 / OpenWrt | не выполнялся | не подтверждено |
| ARM64 Chromium | анализ `coreBundle.js` | артефакты есть, запуск не подтверждён |
| Docker volumes | анализ кода | требует доработки (NET-AUD-02/03) |
| Docker bind `0.0.0.0` | анализ кода | требует `--host 0.0.0.0` |
| Docker non-root/`--no-sandbox` | анализ кода | требует настройки |
| POSIX process tree | тесты с mock, анализ | только анализ/моки |
| POSIX SIGTERM | анализ кода | только анализ |
| macOS Gatekeeper | README | только документация |

## Краткое резюме

- Windows: приложение работает, тесты проходят; temp- и pip-особенности
  описаны/обойдены.
- Linux/macOS: по коду блокеров не найдено, но реальные запуски не
  выполнялись — статус «не подтверждено».
- Docker: главные препятствия — bind `127.0.0.1`, жёсткие пути
  `scheduler_collector.log` и `results/`, отсутствие Docker-документации и
  конфигурации non-root/`--no-sandbox`. Это требует доработки, а не
  переписывания приложения.
- ARM64: Playwright-артефакты и пакеты есть, но запуск не подтверждён.
- Banana Pi R4/OpenWrt: отдельный риск, требуется реальная проверка.

Полный путь к отчёту:
`F:\MyProjects\default-workspace\avito-public-search-probe\cross-platform-docker-readiness-audit.md`.
