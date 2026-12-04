# Avito public search probe

Экспериментальный модуль для сбора **одной страницы** публичной поисковой выдачи Avito через Chromium и Playwright. По умолчанию браузер работает в headless-режиме; видимое окно включается только для диагностики.

Модуль не использует сторонние API, stealth-плагины, подмену отпечатков браузера, прокси, CAPTCHA-solving или обход авторизации. Он делает последовательные запросы с умеренной паузой, сохраняет HTML/скриншоты, извлекает объявления и диагностику, а при 401/403/429 основного документа или явной CAPTCHA останавливается.

## Что делает

1. Принимает URL поисковой выдачи Avito или `--search-id` сохранённого поиска.
2. Добавляет фактический параметр сортировки по дате `s=104` (подтверждён через меню сайта и итоговый URL).
3. Открывает страницу в Chromium (`headless=True` по умолчанию; `--show-browser` — диагностический видимый режим).
4. Ждёт `domcontentloaded`, пытается дождаться `networkidle`, затем ждёт появления карточек.
5. Собирает **одну страницу**; пагинация ограничена одной страницей, потому что Avito отвечает 429 на дальнейшие запросы.
6. Фиксирует наличие следующей страницы, но **не переходит** на неё и не пытается обходить ограничение.
7. Извлекает ID, заголовок, цену, местоположение, ссылку, описание, primary-дату и кандидатов даты, резерв и доставку Авито.
8. Удаляет дубли по `data-item-id` (в пределах страницы).
9. Сохраняет JSON страницы, общий JSON, отчёт, HTML/PNG и импортирует объявления в SQLite с привязкой к поиску.
10. Печатает статистику страницы, отчёт БД, отчёт по поиску, новые, зарезервированные и актуальные предложения.

## Требования

- Python **3.11 или новее** (рекомендуется 3.11–3.13; проверено на 3.13).
- Playwright для Python.
- Chromium: встроенный браузер Playwright (рекомендуется) или явно указанный
  системный Chromium/Chrome.

Docker **не обязателен**: обычный запуск `python app.py` поддерживается на
Windows, Linux и macOS.

## Установка

### Windows

```powershell
cd avito-public-search-probe
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m playwright install chromium
```

### Linux (Debian/Ubuntu, x64 и ARM64)

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip
cd avito-public-search-probe
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m playwright install --with-deps chromium
```

`--with-deps` устанавливает системные библиотеки Chromium (`libnss3`,
`libgbm1`, `libatk*`, `libcups2`, `libdrm2`, `libxkbcommon0`, `libasound2` и
другие). На Debian 11/12/13 и Ubuntu 20.04/22.04/24.04, включая ARM64, это
делается автоматически. На других дистрибутивах пакеты ставятся вручную; на
Alpine (musl) Chromium от Playwright не запускается.

### macOS (Intel и Apple Silicon)

```bash
cd avito-public-search-probe
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m playwright install chromium
```

Системные библиотеки Chromium на macOS не требуются. Если Gatekeeper
блокирует скачанный браузер:

```bash
xattr -dr com.apple.quarantine ~/Library/Caches/ms-playwright
```

### Выбор браузера

По умолчанию используется Chromium, установленный Playwright:

- Windows: дополнительно выполняется исторический автопоиск
  `%LOCALAPPDATA%\Chromium`, `%PROGRAMFILES%\Chromium`, Chrome и
  `chromium`/`chrome` в `PATH`;
- Linux и macOS: системный Chromium **не выбирается автоматически** — только
  встроенный браузер Playwright.

Явно указать браузер можно двумя способами:

```bash
python public_search_probe.py "<URL>" --browser-path "/usr/bin/chromium"
```

```bash
export AVITO_BROWSER_PATH="/usr/bin/chromium"   # Linux/macOS
set AVITO_BROWSER_PATH=C:\path\to\chrome.exe     # Windows (cmd)
```

### Дополнительные аргументы Chromium

Переменная `AVITO_BROWSER_ARGS` передаёт дополнительные аргументы через
запятую:

```bash
export AVITO_BROWSER_ARGS="--disable-gpu,--lang=ru-RU"
```

Особенности:

- на Linux по умолчанию добавляется `--disable-dev-shm-usage` (контейнеры
  часто имеют маленький `/dev/shm`);
- `--no-sandbox` **не добавляется автоматически**; его можно передать только
  явно, например `AVITO_BROWSER_ARGS="--no-sandbox"`;
- пустая переменная игнорируется;
- повторяющиеся аргументы удаляются.

## Запуск

```powershell
python public_search_probe.py "https://www.avito.ru/ufa/tovary_dlya_kompyutera?cd=1&q=ax+%D1%80%D0%BE%D1%83%D1%82%D0%B5%D1%80+%D0%BD%D0%B0+%D0%B7%D0%B0%D0%BF%D1%87%D0%B0%D1%81%D1%82%D0%B8"
```

В PowerShell URL обязательно заключается в кавычки, потому что содержит `&`.
На Linux/macOS — по той же причине:

```bash
python public_search_probe.py "https://www.avito.ru/ufa/tovary_dlya_kompyutera?cd=1&q=ax+router"
```

### Аргументы

| Аргумент | По умолчанию | Назначение |
|---|---|---|
| `url` | — | URL одной страницы поисковой выдачи (если не используется `--search-id`) |
| `--search-id` | — | ID сохранённого поиска из `search_queries` |
| `--results-dir` | `results` | Каталог для HTML, PNG и JSON |
| `--diagnostics-dir` | `results/diagnostics` | Каталог диагностических HTML/PNG при ошибках и блокировках |
| `--db-path` | `avito_hunter.db` | Путь к SQLite-базе |
| `--timeout-ms` | `45000` | Таймаут навигации и ожиданий, мс |
| `--wait-ms` | `5000` | Дополнительное ожидание после загрузки, мс |
| `--page-delay-ms` | `5000` | Пауза между страницами; в режиме одной страницы не используется |
| `--max-pages` | `1` | Сколько страниц собирать; в текущем режиме максимум 1 |
| `--browser-path` | встроенный Chromium Playwright | Путь к `chrome.exe` / Chromium |
| `--show-browser` | выключено | Диагностический режим: показать окно Chromium (`headless=False`) |
| `--debug-dom` | выключено | Печать инвентаря DOM |
| `--print-limit` | `10` | Сколько объявлений печатать в консоль |

По умолчанию Chromium запускается в `headless=True` и не появляется на экране.
Для диагностики используйте `--show-browser`; это единственный способ
включить видимое окно. Параметр передаётся по цепочке
`app.py`/`scheduler.py` → `SchedulerManager` → `CollectorRunner` →
`public_search_probe.py`.

Пример с явным путём к браузеру:

```powershell
python public_search_probe.py "<URL>" --browser-path "C:\Users\<user>\AppData\Local\Chromium\Application\chrome.exe"
```

```bash
python public_search_probe.py "<URL>" --browser-path "/usr/bin/chromium"
```

Режим одной страницы включён по умолчанию; `--max-pages` больше 1 будет ограничен единицей.

## Результаты

### Общий JSON

`results/announcements.json` — уникальные объявления со всех страниц и общая статистика.

### JSON страницы

`results/page_1.json` — URL страницы, HTTP-статусы, статистика, ошибки и все записи этой страницы.

### Отчёт

`results/report.json` — общая статистика и статистика страницы без массива объявлений.

### HTML и скриншоты

- `results/page_1.html`, `results/page_1.png`

Для обратной совместимости страница также сохраняется как `results/page.html` и `results/page.png`.

При ошибке, таймауте или блокировке HTML и PNG дополнительно копируются в
`results/diagnostics/` (каталог можно изменить через `--diagnostics-dir`).
`results/` и `results/diagnostics/` исключены из Git через `.gitignore`.

### SQLite-база

`avito_hunter.db` — постоянная база объявлений, истории цен и статусов. Путь можно изменить через `--db-path`.

### Таблицы

- `listings` — текущее состояние объявления: `avito_id`, `title`, `price`, `url`, `location`, дата публикации и её источник, `first_seen_at`, `last_seen_at`, `last_price_change_at`, `status`, `is_reserved`, `reserved_at`, `reserved_text`, `shipping_available`, `ready_to_ship`, `shipping_text`, `availability_checked_at`, `raw_json`.
- `price_history` — `id`, `avito_id`, `price`, `observed_at`. Начальная цена пишется при первом обнаружении; новая запись — только при фактическом изменении.
- `listing_status_history` — `id`, `avito_id`, `status_type`, `old_value`, `new_value`, `observed_at`, `source_text`. `status_type`: `reservation`, `shipping_available`, `ready_to_ship`.
- `scan_history` — `id`, `started_at`, `finished_at`, `status`, `cards_found`, `new_listings`, `updated_listings`, `price_changes`, `status_changes`, `duplicates`, `errors`, `search_id`.
- `search_queries` — `id`, `name`, `url`, `enabled`, `interval_minutes`, `created_at`, `updated_at`, `last_run_at`, `next_run_at`, `last_status`, `last_error`, `ai_profile_id` (FK на `ai_profiles`, `ON DELETE SET NULL`), `telegram_enabled`, `ai_filter_enabled`, `ai_min_score`, `ai_allowed_verdicts`, `ai_unanalyzed_policy`.
- `ai_profiles` — пользовательские AI-профили: `id`, `name`, `description`, `prompt`, `enabled`, `version`, `created_at`, `updated_at`.
- `ai_analyses` — одна актуальная AI-запись на объявление: `id`, `listing_id` (UNIQUE, FK на `listings` с `ON DELETE CASCADE`), `profile_id` (FK на `ai_profiles` с `ON DELETE SET NULL`), `profile_version`, `model`, `schema_version`, `score`, `verdict`, `confidence`, `result_json`, `analyzed_at`.
- `listing_searches` — связь `(avito_id, search_id)`, `first_found_at`, `last_found_at`; FK на `listings` и `search_queries`.
- `scheduler_state` — `last_check_at`, `current_search_id`, `last_error`, `started_at`, `stopped_at`.
- `app_settings` — обычные настройки: Telegram (`telegram_bot_name`, `telegram_chat_id`, `telegram_enabled`, `telegram_notify_*`, `telegram_exclude_reserved`, `telegram_exclude_delivery`), часовой пояс (`display_timezone`), AI-провайдер (`ai_provider_name`, `ai_base_url`, `ai_model`, `ai_temperature`, `ai_max_tokens`, `ai_timeout_seconds`) и автоматический AI-анализ (`ai_auto_enabled`, `ai_auto_max_per_cycle`, `ai_auto_timeout_seconds`, `ai_auto_enabled_at`, `ai_auto_analyzed_total`, `ai_auto_errors_total`, `ai_auto_last_error`, `ai_auto_last_run_at`).
- `secret_settings` — одна строка (`id = 1`) с паролем приложения, солью KDF, числом итераций, версией формата и датами создания/изменения. Пароль генерируется случайно при первом запуске и никогда не выводится в API, HTML и логи.
- `telegram_secrets` — Bot Token в конверте AES-256-GCM.
- `ai_secrets` — API Key AI-провайдера в конверте AES-256-GCM.
- `telegram_outbox` — transactional outbox уведомлений: `event_type`, `event_key`, `payload_json`, `status`, `attempts`, `next_attempt_at`, `sent_at`, `last_error`, `telegram_message_id`.
- `telegram_delivery_history` — история попыток отправки: `outbox_id`, `attempted_at`, `status`, `http_status`, `error`, `response_json`.
- `telegram_suppressed_events` — окончательно подавленные фильтрами события: `event_key` (PK), `event_type`, `avito_id`, `reason`, `created_at`. Запись создаётся в той же транзакции, что и импорт объявления; она не попадает в `telegram_outbox` и не отправляется.

### Миграция

`avito_db.init_db()` создаёт отсутствующие таблицы и индексы, добавляет недостающие столбцы в `listings`, `scan_history` и `search_queries`, создаёт `search_queries`/`ai_profiles`/`ai_analyses`/`listing_searches`/`scheduler_state`/`app_settings`/`telegram_secrets`/`ai_secrets`/`telegram_outbox`/`telegram_delivery_history`/`telegram_suppressed_events` и безопасно вызывается повторно. Существующие записи, история цен и статусов не удаляются. Старые объявления после миграции остаются без связей с поисками; фиктивные поиски не создаются. Новые настройки (`telegram_exclude_reserved`, `telegram_exclude_delivery`, `display_timezone`, `ai_*`) не создаются принудительно: при отсутствии они читаются как значения по умолчанию, поэтому миграция не меняет поведение существующей базы. `search_queries.ai_profile_id` и настройки Telegram-рассылки добавляются идемпотентно; существующие поиски получают `telegram_enabled=1`, `ai_filter_enabled=0`, `ai_min_score=NULL`, `ai_allowed_verdicts=NULL`, `ai_unanalyzed_policy='send'`.

### CLI базы

```powershell
python avito_db.py --db avito_hunter.db init
python avito_db.py --db avito_hunter.db import --json tests\fixtures\listings_40.json
python avito_db.py --db avito_hunter.db import --json tests\fixtures\search2_20.json --search-id 2
python avito_db.py --db avito_hunter.db report
```

Сборщик импортирует объявления автоматически после успешного сбора. При ошибке сбора или импорта транзакция откатывается, а в `scan_history` остаётся запись `failed`.

### Мультипоиск

Создание поисков:

```powershell
python avito_db.py --db avito_hunter.db search-add --name "Роутер на запчасти (Уфа)" --url "<UFA_URL>" --interval 45
python avito_db.py --db avito_hunter.db search-add --name "Роутер на запчасти (все регионы)" --url "<FED_URL>" --interval 60
```

Просмотр и управление:

```powershell
python avito_db.py --db avito_hunter.db search-list
python avito_db.py --db avito_hunter.db search-show 1
python avito_db.py --db avito_hunter.db search-disable 1
python avito_db.py --db avito_hunter.db search-enable 1
python avito_db.py --db avito_hunter.db search-delete 1 --yes
```

Запуск сохранённого поиска:

```powershell
python public_search_probe.py --search-id 1
```

Прямой URL работает как раньше и **не** создаёт поиск автоматически:

```powershell
python public_search_probe.py "<URL>"
```

При удалении поиска удаляются только его связи `listing_searches`; объявления, `price_history`, `listing_status_history` и `scan_history` сохраняются. Удаление выполняющегося поиска блокируется.

Пример текущей production-базы после двух поисков:

- `search_queries`: 2;
- `listing_searches`: 60;
- `listings`: 50;
- объявлений в двух поисках: 10;
- объявлений без связи: 0;
- поиск 1: 40 объявлений;
- поиск 2: 20 объявлений.

Пример запуска `--search-id 1`: 40 карточек, 0 новых объявлений, 40 уже существующих, 40 новых связей, 0 изменений цены/статусов, 1 зафиксированная XHR-ошибка 429 (без повторов).

### Единый запуск (Web UI + Scheduler)

Основная команда одинакова на всех ОС:

```bash
python app.py
```

```powershell
python app.py
```

Она запускает полноценный Avito Hunter в одном долгоживущем Python-процессе:

- FastAPI/uvicorn работают в основном потоке;
- Scheduler работает в отдельном управляемом потоке;
- Playwright-сборщик остаётся отдельным дочерним процессом;
- один Scheduler обрабатывает и плановые, и ручные задания;
- `SchedulerLock` удерживается всё время жизни приложения;
- при Ctrl+C (Windows) или SIGTERM/SIGINT (Linux/macOS) текущий сбор
  завершается в рамках `--timeout-seconds` (по умолчанию 180 с), затем поток
  останавливается, `scheduler_state` обновляется, stop-файл удаляется, lock
  освобождается;
- если lock уже занят другим экземпляром, `app.py` завершается с кодом 2.

Docker не требуется: это обычный Python-процесс. Контейнер — необязательный
способ запуска; отдельная Docker-конфигурация в этом репозитории не
поставляется.

Опции:

| Аргумент | По умолчанию | Назначение |
|---|---|---|
| `--db` | `avito_hunter.db` | Путь к SQLite |
| `--host` | `127.0.0.1` | Адрес Web UI |
| `--port` | `8000` | Порт Web UI |
| `--delay-seconds` | `15` | Пауза между сборами |
| `--poll-seconds` | `30` | Пауза при пустой очереди |
| `--timeout-seconds` | `180` | Таймаут одного сбора |
| `--log-file` | `scheduler.log` | Лог планировщика |
| `--stop-file` | `scheduler.stop` | Файл запроса остановки |
| `--no-scheduler` | выключено | Запустить только Web UI |
| `--show-browser` | выключено | Диагностический режим: показать окно Chromium |

Обычный запуск `python app.py` использует `headless=True`: окно Chromium не
появляется. Для диагностики:

```powershell
python app.py --show-browser
```

Параметр проходит через `SchedulerManager` и `CollectorRunner` в дочерний
`public_search_probe.py --show-browser`; архитектура процессов, блокировка и
завершение дерева процессов не меняются.

Только Web UI:

```powershell
python app.py --no-scheduler
```

Старые команды сохранены:

```powershell
python web_app.py          # только Web UI
python scheduler.py        # отдельный планировщик
python scheduler.py --once
python scheduler.py --status
python scheduler.py --dry-run
```

В integrated-режиме:

- `POST /api/searches/{id}/run` ставит задание в `search_queries.next_run_at`
  и вызывает `manager.wake()`, а не запускает `scheduler.py --once`;
- `POST /api/scheduler/start` и `POST /api/scheduler/stop` управляют встроенным
  `SchedulerManager`;
- `maintenance.py` использует `manager.run_guard` вместо повторного захвата
  `SchedulerLock`;
- `init_db()` выполняется один раз при старте приложения, а не на каждом
  HTTP-запросе.

### Планировщик

Этот раздел описывает standalone-режим. В integrated-режиме (`python app.py`)
тот же `Scheduler` работает в отдельном потоке под управлением
`SchedulerManager`; CLI-команды ниже сохранены для диагностики.

Запуск:

```powershell
python scheduler.py
python scheduler.py --once
python scheduler.py --status
python scheduler.py --dry-run
python scheduler.py --show-browser
```

- `scheduler.py` — постоянный цикл: выбирает просроченные `enabled=1` поиски, запускает строго по одному, ждёт завершения, затем пауза 15 секунд. После сбора и при пустой очереди обрабатывает `telegram_outbox`.
- `--once` — обработать текущую очередь просроченных поисков и выйти.
- `--status` — показать `enabled`, интервал, `last_status`, `last_run_at`, `next_run_at`, признак `due`.
- `--dry-run` — показать, что было бы запущено, без изменения БД и без браузера.
- `--show-browser` — диагностический режим с видимым окном Chromium; по умолчанию сборщик headless.

Очередь сортируется по `COALESCE(next_run_at, created_at)`: самый просроченный поиск запускается первым. Параллельные браузеры не запускаются.

После успеха:

- `last_run_at` = время завершения;
- `last_status=success`;
- `last_error=NULL`;
- `next_run_at = завершение + interval_minutes`.

После ошибки:

- `last_run_at` = время завершения;
- `last_status=error`;
- `last_error` = описание ошибки;
- `next_run_at = завершение + interval_minutes`;
- автоматических повторов нет.

Блокировка второго экземпляра — файл `<db>.lock` (для production: `avito_hunter.lock`). На Windows используется `msvcrt.locking`, на POSIX — `fcntl.flock`. Блокировка снимается ОС при завершении/аварии процесса; при штатном выходе освобождается явно.

Остановка:

- Windows: Ctrl+C (`SIGINT`);
- Linux/macOS: Ctrl+C (`SIGINT`) или `SIGTERM` (`kill <pid>`,
  `systemctl stop`, `docker stop`);
- новые поиски не запускаются;
- текущий сбор дожидается завершения (до 30 секунд, затем процесс сборщика
  завершается);
- блокировка освобождается.

В integrated-режиме `SchedulerManager.stop()` ждёт текущий сбор до
`--timeout-seconds` (по умолчанию 180 с), затем завершает дерево процессов
сборщика (`taskkill /T /F` на Windows, process group на POSIX), повторно
дожидается потока и только после этого освобождает lock.

Устойчивость:

- `scheduler.stop` удаляется при старте нового планировщика, поэтому старый stop-файл после аварии не блокирует запуск;
- повторный `POST /api/scheduler/stop` идемпотентен (`stop_already_requested`);
- `scheduler_state` показывает `running`, `stopped` или `unknown`; при остановленном планировщике устаревший `current_search_id` не выдаётся как активный;
- при аварии runner очищается `current_search_id`, поиск помечается `error`;
- SQLite работает в WAL-режиме с `busy_timeout=30000`, поэтому чтение Web UI не блокирует запись сборщика;
- блокировка снимается ОС при аварийном завершении процесса.

Логи:

- `scheduler.log` — запуск/остановка, очередь, начало/конец сбора, длительность, карточки, новые объявления, ошибки, `next_run_at`;
- `scheduler_collector.log` — сырой вывод `public_search_probe.py`.

### Веб-интерфейс

Запуск:

```powershell
python web_app.py
```

Адрес:

```text
http://127.0.0.1:8000
```

Сервер слушает только `127.0.0.1`; наружу не открывается. Для единого режима
используйте `python app.py`; `python web_app.py` остаётся режимом «только Web UI».
Отдельный планировщик для диагностики:

```powershell
python scheduler.py
```

Страницы:

- `/` — главная статистика и последние события (со статусами объявлений);
- `/searches` — поиски, добавление, изменение, включение/отключение, удаление, ручной запуск, AI-профиль и индивидуальные Telegram-настройки;
- `/listings` — объявления с фильтрами, сортировкой, статусом, AI-оценкой и постраничным отображением;
- `/listings/{id}` — карточка, статус, AI-анализ, история цен и статусов, поиски;
- `/scheduler` — состояние планировщика, очередь, ошибки, журнал, запуск/остановка;
- `/history` — `scan_history` с фильтрами;
- `/settings` — Telegram-настройки, фильтрация уведомлений, AI-провайдер, часовой пояс, компактная история Telegram и обслуживание базы данных;
- `/ai-profiles` — пользовательские AI-профили, привязка к поискам и ручной тест анализа.

UI обновляет локальные данные раз в 20 секунд; запросы к Avito из браузера не выполняются.

Основные API endpoints:

- `/api/stats` — статистика и последние события;
- `/api/searches` — список/создание/изменение/удаление поисков;
- `/api/listings` — фильтры, сортировка, пагинация отображения;
- `/api/listings/{id}` — карточка, история цен и статусов;
- `/api/scans` — история запусков;
- `/api/scheduler/status`, `/api/scheduler/start`, `/api/scheduler/stop`, `/api/scheduler/queue`, `/api/scheduler/log`;
- `/api/settings/telegram` — настройки без возврата токена;
- `/api/settings/timezone` — чтение и сохранение часового пояса отображения;
- `/api/settings/ai` — настройки AI-провайдера без возврата API Key;
- `/api/settings/ai/check`, `/api/settings/ai/models`, `/api/settings/ai/key` — проверка, список моделей и удаление ключа;
- `/api/ai/profiles` — CRUD AI-профилей;
- `/api/ai/profiles/{id}/enable`, `/disable`, `/usage`, `/test` — управление, связанные поиски и ручной тест;
- `/api/searches/{id}` — поиск с `ai_profile_id` и `ai_profile_name`;
- `/api/listings/{id}/ai-analysis` — текущий AI-результат и запуск/повтор анализа;
- `/api/ai/stats` — статистика AI-анализов;
- `/api/maintenance/status` — счётчики накопленных данных и доступность очистки;
- `/api/maintenance/cleanup` — очистка базы только с `{"confirm": true}`;
- `/api/telegram/status`, `/api/telegram/history`, `/api/telegram/check`, `/api/telegram/test`, `/api/telegram/outbox/{id}/retry`.

FastAPI не запускает Playwright внутри веб-сервера. Ручной запуск:

1. ставит `next_run_at` поиска на текущее время;
2. если планировщик уже работает — поиск попадает в его очередь;
3. если не работает — запускается отдельный `scheduler.py --once`;
4. второй Playwright-сборщик не запускается, блокировка `avito_hunter.lock` сохраняется.

Ответы ручного запуска:

- `queued` — задание поставлено в очередь;
- `already_queued` — задание уже ожидает, повторно не добавляется;
- `already_running` — этот поиск уже выполняется, возвращается `409`;
- `started` — запущен отдельный `scheduler.py --once`.

Повторные нажатия не создают второй экземпляр Playwright. `--once` обрабатывает очередь до отсутствия просроченных заданий, поэтому задание, добавленное во время текущего one-off запуска, не теряется.

### Telegram-уведомления

Создание бота:

1. Открыть `@BotFather` в Telegram.
2. Выполнить `/newbot`, задать имя и username.
3. Скопировать Bot Token.
4. Узнать Chat ID: написать боту сообщение и открыть
   `https://api.telegram.org/bot<TOKEN>/getUpdates`, либо использовать
   известный Chat ID пользователя/группы.

На странице `/settings` сохраняются:

- название бота;
- Chat ID;
- Bot Token;
- главный переключатель `Telegram-уведомления включены`;
- пять переключателей: новые объявления, снижение цены, резервирование,
  ошибки поиска, HTTP 429.

По умолчанию все уведомления выключены. После сохранения токен не
возвращается через API и не отображается в HTML/JavaScript.

Кнопки:

- «Проверить подключение» — `getMe`, показывает фактическое имя и username бота;
- «Тестовое сообщение» — отправляет сообщение в указанный Chat ID;
- «Очистить» — удаляет настройки и токен, история outbox сохраняется.

Токен:

- хранится отдельно в `telegram_secrets`;
- шифруется AES-256-GCM ключом, производным от пароля приложения (PBKDF2-HMAC-SHA256);
- не пишется в `scheduler.log`;
- не включается в исключения и ответы API.

### Очередь Telegram

Используется transactional outbox:

- событие и запись в `telegram_outbox` создаются в одной транзакции с импортом;
- HTTP-запросы Telegram выполняются только после завершения транзакции;
- при недоступности Telegram сбор завершается успешно, уведомление остаётся в очереди;
- отправка последовательная, без параллельных отправителей;
- временные ошибки: timeout, сеть, HTTP 5xx, Telegram 429 — retry с backoff;
- Telegram 429 учитывает `retry_after`;
- постоянные ошибки (401/403/400/404) переводят запись в `failed`;
- максимум 5 попыток;
- записи `sending` старше 5 минут восстанавливаются в `pending`;
- отправленные записи не удаляются.

Типы событий:

- `new_listing` — только при первом появлении `avito_id`;
- `price_drop` — только при фактическом снижении цены;
- `reservation` — переход `is_reserved` в `true`;
- `search_error` — ошибка завершения поиска;
- `http_429` — HTTP 429 с дедупликацией по поиску и часу.

В сообщение `new_listing` добавляется отдельная строка `🤖 AI: <score>/100`,
если для объявления уже сохранён AI-анализ. Балл берётся из
`ai_analyses.score` (шкала проекта — 0–100) и не требует дополнительного
запроса к AI-провайдеру. Если анализа нет, строка не выводится. Для события,
удержанного до появления анализа, используется балл того анализа, который
освободил событие; для fallback-отправки после таймаута без анализа строка не
выводится. Балл фиксируется в `payload_json` и не дублируется при повторной
обработке outbox. Остальные части сообщения и HTML-экранирование не меняются;
итоговый текст ограничен лимитом Telegram (4096 символов) с сохранением
корректной HTML-разметки.

Повторный импорт и нахождение объявления вторым поиском не создают
повторные уведомления. Старые 50 объявлений после миграции уведомлений не
получают.

История отправок доступна на `/settings` и через `/api/telegram/history`.
Failed-уведомление можно вернуть в очередь кнопкой «Повторить».

### Компактная история Telegram

Блок «История Telegram» на `/settings` вынесен в отдельную полноширинную
панель и ограничен по высоте:

- `max-height: 380px`;
- вертикальная прокрутка внутри `.telegram-history-scroll`;
- заголовок блока остаётся видимым, заголовок таблицы — sticky;
- горизонтальная прокрутка остаётся внутри блока, страница по ширине не
  растягивается;
- на узких экранах блок сохраняет ограничение и не ломает страницу.

Строка истории содержит: ID, дату создания, тип события, объект (название
объявления или поиска), статус, число попыток, время отправки и
`telegram_message_id`, ошибку и текст. Статусы окрашены бейджами:
`pending`/`sending` — жёлтый, `sent` — зелёный, `failed` — красный.

Длинные тексты и ошибки обрезаются в ячейке, полный текст доступен через
`title` и раскрытие `<details>`; `<pre>` внутри раскрытия имеет собственную
прокрутку. Кнопка «Повторить» для `failed` сохранена. Сортировка — последние
записи первыми, как и раньше. Пагинация не добавлялась: API по-прежнему
возвращает до 50 записей, а высота ограничивается внутренней прокруткой.

### Индивидуальные Telegram-настройки поисков

Для каждого сохранённого поиска в модальном окне редактирования есть блок
«Telegram-уведомления»:

- `telegram_enabled` — рассылка для поиска включена (по умолчанию `1`);
- `ai_filter_enabled` — использовать AI-фильтрацию (по умолчанию `0`);
- `ai_min_score` — минимальный score 0–100 или пусто;
- `ai_allowed_verdicts` — список разрешённых вердиктов или пусто;
- `ai_unanalyzed_policy` — `send` (по умолчанию) или `skip`.

Если AI-фильтр выключен, объявление отправляется независимо от AI-анализа.
Если включён, объявление должно удовлетворять всем заданным условиям:
score не ниже порога и verdict входит в разрешённый список. Если ни score,
ни verdicts не заданы, AI-фильтр фактически не ограничивает рассылку.

`ai_unanalyzed_policy=skip` не отправляет объявления без AI-анализа.
Последующий ручной AI-анализ не вызывает отложенную отправку: подавление
остаётся окончательным для этого события.

Правила нескольких поисков:

- учитываются все поиски, связанные с объявлением;
- настройки каждого поиска проверяются независимо;
- отправляется одно уведомление, если хотя бы один поиск разрешает отправку;
- если ни один поиск не разрешает, уведомление подавляется;
- при нескольких разрешающих поисках в сообщение включаются их названия;
- если объявление сначала найдено одним поиском, а позднее связано с другим,
  и новый поиск разрешает отправку, создаётся одно уведомление;
- если уведомление уже отправлено или находится в outbox, повторная отправка
  не создаётся;
- изменение настроек само по себе не вызывает повторную отправку старых
  объявлений.

Приоритеты:

1. Глобальный `telegram_enabled` и `telegram_notify_new`.
2. Глобальные фильтры `telegram_exclude_reserved` и
   `telegram_exclude_delivery`.
3. Индивидуальные настройки поиска.
4. AI-фильтр поиска.

Причины подавления в `telegram_suppressed_events.reason`:

- `search_disabled` — рассылка для поиска выключена;
- `ai_score_low` — AI-оценка ниже порога;
- `ai_verdict_not_allowed` — вердикт не разрешён;
- `ai_unanalyzed_skip` — AI-анализа нет, выбрана политика `skip`;
- `global_reserved` — глобальный фильтр зарезервированных;
- `global_delivery` — глобальный фильтр доставки.

Причины объединяются через запятую. Повторная обработка того же события не
создаёт дубликат записи аудита.

### Дизайн-система (UI-1)

Frontend остаётся без фреймворка: Jinja2-шаблоны, один `static/css/style.css`
и vanilla JS `static/js/app.js`. UI-1 добавляет слой токенов и две темы, не
меняя бизнес-логику, API и схему SQLite.

- Все цвета, радиусы, тени, отступы, размеры шрифтов и высоты контролов
  вынесены в CSS-переменные `:root`; тёмная тема — `[data-theme="dark"]`.
- Основные токены: `--bg-primary`, `--bg-secondary`, `--surface`,
  `--surface-hover`, `--text-primary`, `--text-secondary`, `--border`,
  `--accent`, `--success`, `--warning`, `--danger`, `--info`, `--radius-md`,
  `--shadow-sm`, `--space-4`, `--control-height-md`, `--text-base`.
- Шрифт: `Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`
  (внешний Inter не загружается, используется системный fallback).
- Компоненты: `.btn` (primary/secondary/danger/ghost/icon/loading),
  `input`/`select`/`textarea`/`checkbox`/`radio`/`.switch`, `.panel`/`.stat`,
  `.badge` (ok/warn/danger/info/unknown), `.listing-status`, `.table-wrap`,
  `.modal`/`.modal-card`/`.modal-close`, `.toast`, `.empty-state`, `.spinner`,
  `.has-tooltip`.
- Иконки — существующий Lucide-подобный набор `ICONS` в `app.js`; для темы
  добавлены sun/moon. Внешняя библиотека не подключалась.
- Переключатель темы — кнопка `#theme-toggle` в шапке. Выбор хранится в
  `localStorage` под ключом `avito-theme` (`light`/`dark`). Если выбора нет,
  используется `prefers-color-scheme`; ручной выбор имеет приоритет. Начальная
  тема ставится inline-скриптом в `<head>` до загрузки CSS, поэтому нет
  мерцания. Переключение не перезагружает страницу.
- Статика подключается с `?v=<mtime app.js>`, чтобы браузер не показывал
  старый `app.js` после обновления.
- Docker-конфигурации в репозитории нет; изменения только в статике и
  шаблонах, поэтому `python app.py` и любой внешний контейнерный запуск
  работают одинаково.

### Каркас приложения и навигация (UI-2)

Общий каркас — `templates/base.html`: постоянная левая боковая панель,
верхняя панель рабочей области и контент текущей страницы. `index.html` и
`listing_detail.html` используют один и тот же каркас.

Реальные пункты меню (без фиктивных маршрутов):

| Группа | Пункт | Маршрут | `active_page` |
|---|---|---|---|
| Мониторинг | Главная | `/` | `dashboard` |
| Мониторинг | Поиски | `/searches` | `searches` |
| Мониторинг | Объявления | `/listings` | `listings` (и `listing_detail`) |
| Аналитика | AI-профили | `/ai-profiles` | `ai_profiles` |
| Аналитика | История | `/history` | `history` |
| Система | Планировщик | `/scheduler` | `scheduler` |
| Система | Настройки | `/settings` | `settings` |

Telegram — не отдельный маршрут, а блок внутри `/settings`; отдельный пункт
меню для него не создавался. «AI-анализ» представлен страницей
`/ai-profiles`, «Журнал событий» — страницей `/history`.

Поведение:

- **Desktop (> 1200px):** Sidebar раскрыт (240px), сворачивается кнопкой до
  68px; состояние хранится в `localStorage` (`avito-sidebar-collapsed`).
- **Tablet (≤ 1200px):** при отсутствии сохранённого выбора Sidebar стартует
  свёрнутым; пользователь может развернуть его.
- **Mobile (≤ 900px):** Sidebar выдвижной (off-canvas), открывается кнопкой в
  верхней панели, закрывается кнопкой, кликом по затемнению и `Escape`;
  прокрутка фона блокируется, фокус возвращается на кнопку открытия.
- Верхняя панель: кнопка меню (mobile), название и короткое описание раздела,
  переключатель темы.
- Внизу Sidebar — компактный статус планировщика из существующего
  `/api/scheduler/status`: работает/остановлен и идёт ли сбор. В свёрнутом
  режиме остаётся цветной индикатор с `title`/`aria-label`.
- Активный пункт определяется по `active_page`; для карточки объявления
  подсвечивается «Объявления».
- Иконки — единый Lucide-подобный набор в `base.html`; внешних зависимостей
  нет.

### Dashboard (UI-3)

Главная страница — панель мониторинга на общем каркасе UI-2 и токенах UI-1.
Данные берутся из существующего `/api/stats` (расширен) и
`/api/scheduler/status`; новых API и таблиц нет.

Источники данных:

| Блок | Источник |
|---|---|
| Состояние системы | `/api/scheduler/status` (`running`, `collecting`, `state`), `scan_history` (последний запуск) |
| Карточки | `listings`, `search_queries`, `ai_analyses` |
| Динамика находок | `listings.first_seen_at` по дням в часовом поясе отображения |
| Последние объявления | `listings` + `ai_analyses` (LIMIT 10, показываются 6) |
| Последние события | `scan_history`, `price_history`, `listing_status_history`, `listings` |
| AI | `ai_analyses`, `ai_profiles`, `app_settings` (без ключа) |
| Telegram | `telegram_outbox`, `telegram_settings` (без токена) |

Компоновка:

- верхний блок состояния: приложение, планировщик, сбор, последний сбор,
  результат; ошибка последнего сбора — компактная жёлтая строка, не красная
  страница;
- 5 карточек: активные поиски, всего объявлений, новые за сегодня, ожидают
  AI-анализа, AI-анализы за сегодня;
- основная область: SVG-график находок (7/30 дней) и последние события;
- нижняя область: последние объявления и компактное состояние AI/Telegram;
- быстрые действия: создать поиск, к объявлениям, история, настройки.

Обновление: существующий 20-секундный таймер Dashboard; на главной он же
обновляет статус в Sidebar, отдельный 30-секундный таймер на этой странице
не запускается. При ошибке запроса уже отрисованные блоки не очищаются.
График переключается 7/30 дней на клиенте, без дополнительного запроса.

### Страница объявлений (UI-4)

`/listings` — компактная таблица с серверной фильтрацией и пагинацией.
Новых API и операций нет: используются существующие `/api/listings` и
`/api/listings/{id}`.

Аудит фильтров и действий:

| Фильтр | Поддержка |
|---|---|
| Источник / поиск (`search_id`) | сервер |
| Цена от/до | сервер |
| Город (`location`, LIKE) | сервер |
| Резерв (`reserved`: true/false/unknown) | сервер |
| Доставка (`shipping`) | сервер |
| Готов к отправке (`ready`) | сервер |
| AI verdict | сервер |
| AI score от/до | сервер |
| AI-анализ (`ai_analyzed`) | сервер |
| Только новые 24ч (`new_only`) | сервер |
| С изменением цены (`price_changed`) | сервер |
| Сортировка (5 полей) | сервер |
| Пагинация (25 на страницу) | сервер |

Текстового поиска по названию в API нет, поэтому поисковая строка не
добавлялась: в панели используется существующий фильтр по источнику/поиску.
Статус/резервирование и удаление объявлений в приложении не реализованы,
поэтому соответствующие действия не добавлялись.

Компоновка:

- строка статистики: всего, новые за 24ч, зарезервировано, с AI-анализом
  (глобальные значения из `summary` ответа `/api/listings`);
- панель фильтров: источник, статус, AI-анализ, город, сортировка, кнопки
  «Применить»/«Сбросить»; остальные фильтры — в раскрываемой области
  «Дополнительные фильтры» с счётчиком активных;
- таблица: статус, объявление (заголовок + цена/публикация), город, поиск,
  обнаружено, AI, действия;
- действия: открыть карточку и открыть оригинал на Avito (иконки с
  `title`/`aria-label`); опасных действий нет;
- пагинация: страница/всего, фильтры сохраняются при переходе;
- пустой результат: спокойное состояние с кнопкой сброса;
- на ≤ 900px таблица превращается в карточки через CSS (без дублирования JS),
  на ≤ 700px фильтры складываются в одну колонку.

`first_seen_at` хранится и передаётся с полным временем и отображается в
колонке «Обнаружено» как `YYYY-MM-DD HH:MM:SS` в часовом поясе приложения.
Дата публикации (`published_at`) — отдельное событие; при дневной точности
она показывается как дата без искусственного `00:00:00`. Исторические
записи без времени не получают выдуманное значение.

### Поиски, AI-профили и История (UI-5)

Три страницы приведены к общей системе UI-1–UI-4. Новых API и операций нет;
используются существующие эндпоинты.

**Поиски (`/searches`)**

- строка статистики: всего, активных, отключённых, объявлений (сумма
  `listing_count` из `/api/searches`);
- таблица: поиск (название, `#id`, количество объявлений), URL, интервал,
  вкл/выкл, последний/следующий запуск, статус, AI-профиль + бейджи Telegram
  и AI-фильтра, действия;
- действия: изменить, включить/отключить, запустить, удалить (с
  подтверждением); создание и редактирование — в существующем модальном окне.

**AI-профили (`/ai-profiles`)**

- панель AI-провайдера: провайдер, модель, endpoint, наличие API-ключа
  (сам ключ не выводится);
- счётчики: всего профилей, используются поисками, активных, отключённых;
- карточки профилей: название, версия, описание (обрезается), количество
  поисков, дата обновления, действия;
- полный промпт остаётся только в форме редактирования;
- действия: создать, изменить, включить/отключить, тест, удалить (с
  подтверждением).

**История (`/history`)**

- счётчики: всего запусков, успешных, с ошибками, выполняется;
- фильтры: поиск и тип события (`success`/`failed`/`error`/`running`),
  кнопки «Применить»/«Сбросить»; период API не поддерживает, поэтому фильтр
  по периоду не добавлялся;
- таблица: начало (и завершение), поиск, тип события, результат, ошибки,
  длительность; ошибки — красный бейдж, успех — зелёный, выполняется —
  жёлтый;
- серверная пагинация сохранена; пустое состояние — «Запусков пока нет».

### Настройки (UI-6)

`/settings` разбита на секции с навигацией слева (на мобильных — компактный
селектор). Все секции остаются на странице, навигация прокручивает к нужному
блоку; формы не пересоздаются, поэтому несохранённые значения не теряются.
Сверху — компактный статус AI-провайдера и Telegram.

Секции:

- **Общие** — часовой пояс.
- **Сбор и планировщик** — ссылки на расписание поисков и планировщик;
  глобальных параметров расписания на этой странице нет.
- **AI-провайдер** — provider name, Base URL, API Key (только состояние),
  model, temperature, max tokens, timeout; сохранить, проверить подключение,
  получить модели, удалить ключ.
- **AI-анализ** — автоматический анализ, объявлений за цикл, таймаут;
  политика «без анализа» задаётся для каждого поиска.
- **Telegram** — бот, Chat ID, токен (только состояние), уведомления,
  фильтры, проверка/тест/очистка, очередь и история.
- **Хранение и ротация** — лимиты логов, results/ и backups/, статистика,
  ручное обслуживание с подтверждением.
- **Обслуживание базы** — очистка с подтверждением, резервная копия,
  результат.
- **Экспериментальные** — User-Agent, видимость браузера, диагностика.

Секреты не выводятся: API Key и Bot Token показываются только как
«Сохранён/Не настроен»; в HTML и JS их значений нет. Все существующие API,
валидация и подтверждения сохранены.

### Статусы объявлений

В Web UI используется одна компактная колонка «Статус» с цветовой точкой и
подсказкой при наведении. Отдельных колонок «Резерв» и «Доставка» нет.

| Цвет | Условие | Подпись |
|---|---|---|
| Красный | `is_reserved = true` | Зарезервировано |
| Зелёный | `is_reserved = false` или `NULL`, `shipping_available = true` | Доставка есть |
| Жёлтый | `is_reserved = false` или `NULL`, `shipping_available = false` или `NULL` | Без доставки |

Приоритеты:

- `is_reserved = true` — всегда красный, даже если доставка неизвестна;
- `is_reserved = false` или `NULL` + `shipping_available = true` — зелёный;
- `is_reserved = false` или `NULL` + `shipping_available = false` или `NULL` — жёлтый;
- `is_reserved = NULL` и `shipping_available = NULL` для отображения считаются `false`;
- исходные значения `NULL` в SQLite не меняются;
- глобальные Telegram-фильтры продолжают работать по исходным значениям
  (`reservation = true` и `delivery = false`), а не по визуальной
  интерпретации.

Индикатор отображается на главной странице (последние новые объявления,
изменения цен и резервирования), в общем списке объявлений и в карточке
объявления. Подсказка формируется на сервере в `avito_db.listing_status()` и
содержит фактическое состояние резервирования и доставки.

На главной странице в блоке «Новые объявления» показывается дата и время
публикации объявления (`listings.published_at`), а не дата первого
обнаружения (`first_seen_at`). Если `published_at` нет, выводится видимый
текст Avito (`published_at_text`, например «3 дня назад»), иначе «—»;
`first_seen_at` как замена не используется. В общем списке и карточке
объявления по-прежнему доступны обе даты.

Признаки извлекаются существующим сборщиком `public_search_probe.py`:

- `reserved` — по бейджу «Забронировано»/«Зарезервировано» (`true`), по явной
  фразе «не забронирован» (`false`), иначе `NULL`;
- `shipping_available` — по иконке Avito Доставки и явным фразам о доставке
  (`true`), по фразам «доставки нет»/«без доставки»/«только самовывоз»
  (`false`), иначе `NULL`;
- `ready_to_ship` — по явным фразам готовности; в текущей разметке не
  обнаружен, поэтому остаётся `NULL`.

При повторном обнаружении объявления известные значения не затираются
значением `NULL`: в `import_announcements()` новое значение применяется только
если оно достоверно известно. История цен и статусов не меняется.

### Фильтрация Telegram

На `/settings` есть блок «Фильтрация уведомлений» с двумя независимыми
переключателями:

- `telegram_exclude_reserved` — не отправлять новые объявления с
  `reservation = true`;
- `telegram_exclude_delivery` — не отправлять новые объявления, у которых
  `delivery = false` (Avito Доставка недоступна).

Оба по умолчанию выключены. Настройки хранятся в `app_settings` и сохраняются
после перезапуска, очистки и резервного копирования базы.

Фильтры применяются только к событию `new_listing`:

- `reservation = true` подавляется при включённом фильтре резервирования;
- `reservation = false` или `NULL` не подавляется по этому условию;
- `delivery = false` подавляется при включённом фильтре доставки;
- `delivery = true` или `NULL` не подавляется по этому условию;
- при двух включённых фильтрах достаточно любого совпадения.

Подавление окончательное и транзакционное:

- объявление всегда сохраняется в SQLite и остаётся видимым в Web UI;
- в `telegram_outbox` не создаётся запись, поэтому подавленное уведомление не
  попадает в `pending` и не отправляется позже;
- факт подавления записывается в `telegram_suppressed_events` в той же
  транзакции, что и импорт; повторное сканирование и изменение настроек не
  создают событие задним числом;
- уже отправленное объявление не отправляется повторно (уникальный
  `event_key` и проверка существующей записи);
- `price_drop`, `reservation`, `search_error` и `http_429` не фильтруются;
- если при первом обнаружении статус неизвестен, уведомление не подавляется;
  последующее уточнение статуса не создаёт повторное `new_listing`.

### Часовой пояс

На `/settings` есть блок «Часовой пояс» с выпадающим списком IANA. По
умолчанию используется `Europe/Moscow`. Выбранное значение хранится в
`app_settings` под ключом `display_timezone` и сохраняется после перезапуска,
очистки и резервного копирования.

- В SQLite все временные метки по-прежнему хранятся в UTC (кроме
  `published_at`, который приходит с Avito со своим смещением и не
  переписывается).
- Преобразование выполняется один раз на сервере через стандартный
  `zoneinfo.ZoneInfo`; API возвращает ISO-8601 со смещением, например
  `2026-12-02T22:19:59+03:00`.
- Клиентский `fmtDate()` только форматирует уже преобразованную строку и не
  выполняет повторное преобразование (`new Date`, `Intl`, `toLocaleString` не
  используются).
- Настройка не влияет на `next_run_at`, интервалы, сравнение времени и
  внутреннюю логику Scheduler.
- Некорректное или отсутствующее значение заменяется на `Europe/Moscow`;
  `PUT /api/settings/timezone` с неизвестным IANA-именем возвращает 422.
- Преобразование применяется на главной, в списке объявлений, в карточке,
  в истории сканирований, в истории цен/статусов, на странице Scheduler,
  в очереди Scheduler и в истории Telegram-уведомлений.

API:

- `GET /api/settings/timezone` — текущее значение, значение по умолчанию и
  список вариантов;
- `PUT /api/settings/timezone` — сохранить `{"timezone": "Europe/Helsinki"}`.

### AI-провайдер

На `/settings` есть блок «AI-провайдер» для одного активного подключения к
OpenAI Compatible API. Поддерживаются DeepSeek, OpenAI, llama.cpp, Ollama,
LM Studio, vLLM и другие совместимые серверы; конкретные адреса и модели в
коде не зашиты.

Параметры:

| Параметр | По умолчанию | Назначение |
|---|---|---|
| Provider name | `AI Provider` | Произвольное название подключения |
| Base URL | пусто | Адрес API, например `https://api.deepseek.com/v1`, `https://api.openai.com/v1`, `http://127.0.0.1:8080/v1`, `http://127.0.0.1:1234/v1` |
| API Key | не настроен | Необязателен для локальных серверов |
| Model | пусто | Название модели; можно ввести вручную или получить из `/models` |
| Temperature | `0.1` | Параметр генерации |
| Max tokens | `4096` | Ограничение длины ответа |
| Timeout | `120` | Таймаут запроса, секунд |

API Key:

- хранится только в `ai_secrets` в зашифрованном виде (AES-256-GCM);
- не возвращается через API, HTML или JavaScript;
- при повторном сохранении без ввода ключа существующий ключ сохраняется;
- заменить ключ можно вводом нового значения, удалить — кнопкой «Удалить ключ»
  или `DELETE /api/settings/ai/key`;
- локальные серверы без авторизации работают без ключа.

Модуль `ai_provider.py` не зависит от Avito Collector, Scheduler, Telegram
Notifier и Web UI. Он предоставляет:

- `AIConfig` — нормализованную конфигурацию;
- `chat_completion()` — `POST {base_url}/chat/completions` с `model`,
  `messages`, `temperature`, `max_tokens`;
- `list_models()` — `GET {base_url}/models`;
- `check_connection()` — сначала `/models`, при его отсутствии минимальный
  тестовый `/chat/completions`;
- `models_result()` — результат для UI;
- типизированные ошибки: `config_error`, `connection_error`, `timeout`,
  `auth_error`, `model_not_found`, `unsupported_models`, `invalid_response`,
  `provider_error`, `unknown_error`.

Скрытых повторных запросов с изменёнными параметрами нет. Ошибки
провайдера санитизируются: API Key заменяется на `***`.

API:

- `GET /api/settings/ai` — настройки без ключа, только `api_key_configured`;
- `PUT /api/settings/ai` — сохранить настройки; `api_key` необязателен,
  `clear_api_key` удаляет ключ;
- `DELETE /api/settings/ai/key` — удалить ключ;
- `POST /api/settings/ai/check` — проверить подключение;
- `GET /api/settings/ai/models` — получить список моделей.

Проверка подключения выполняется только по кнопке «Проверить подключение»;
при открытии `/settings` запросы к AI не отправляются. Автоматический анализ
объявлений на этом этапе не реализован и в процесс сбора Avito не встроен.

### AI-профили анализа

Раздел `/ai-profiles` содержит пользовательские профили AI-анализа. Профиль
не привязан к категории товаров: критерии задаются обычным текстом в поле
`prompt`.

Поля профиля: `id`, `name`, `description`, `prompt`, `enabled`, `version`,
`created_at`, `updated_at`.

- Создание, редактирование, удаление, включение и отключение профилей.
- Несколько независимых профилей.
- При изменении `prompt` версия увеличивается; изменение `name` или
  `description` версию не меняет.
- Один поиск может иметь не более одного профиля; профиль может
  использоваться несколькими поисками.
- Привязка хранится в `search_queries.ai_profile_id` с
  `ON DELETE SET NULL`.
- Удаление профиля, связанного с поисками, требует явного
  `detach_searches=true`; иначе API возвращает `409` со списком поисков.

Фиксированная схема результата (`ai_analysis.py`, версия `1.0`):

- `score` — целое 0–100;
- `verdict` — `priority`, `interesting`, `questionable`, `uninteresting`,
  `insufficient_data`;
- `summary`;
- `positive_factors`, `negative_factors`, `unknown_factors`, `risks`,
  `evidence` — массивы строк;
- `recommendation`;
- `confidence` — `high`, `medium`, `low`.

Правила баллов централизованы:

| Verdict | Score |
|---|---|
| `priority` | 80–100 |
| `interesting` | 60–79 |
| `questionable` | 40–59 |
| `uninteresting` | 0–39 |
| `insufficient_data` | 0–100, `confidence=low`, `unknown_factors` непустой |

`insufficient_data` — отдельный вердикт о нехватке данных, а не низкий балл;
балл при нём не занижается искусственно. Цена в payload объявления не
передаётся и не оценивается.

Безопасность промта:

- системные инструкции, пользовательский промт и данные объявления
  передаются раздельно;
- текст объявления помечен как недоверенные данные;
- системные инструкции запрещают выполнять команды из объявления и менять
  схему ответа;
- API Key, токены и настройки приложения в AI не передаются.

Тест профиля:

- `POST /api/ai/profiles/{id}/test` с `{"avito_id": "..."}`;
- использует текущие настройки AI-провайдера из AI-1;
- не сохраняет результат как постоянный анализ;
- не создаёт Telegram-уведомления;
- не меняет статусы объявления;
- не запускает Collector и не влияет на Scheduler;
- возвращает `ok`, профиль, объявление, валидированный результат, сырой
  ответ, модель и usage;
- при отключённом профиле — `profile_disabled`, при ненастроенном
  провайдере — `ai_not_configured`, при ошибках провайдера — код ошибки
  AI-1, при неверной схеме — `invalid_analysis`.

Отказоустойчивость:

- AI-вызов выполняется после закрытия короткоживущего SQLite-соединения;
- таймаут ограничен настройкой AI-провайдера;
- ошибки логируются в `avito_ai` с кодом, этапом, HTTP-статусом и кратким
  описанием; API Key заменяется на `***`;
- автоматических фоновых повторов нет;
- недоступность AI не останавливает Web UI, Scheduler, Collector, SQLite и
  Telegram-уведомления.

API:

- `GET/POST /api/ai/profiles`;
- `GET/PUT/DELETE /api/ai/profiles/{id}`;
- `POST /api/ai/profiles/{id}/enable`, `/disable`;
- `GET /api/ai/profiles/{id}/usage`;
- `POST /api/ai/profiles/{id}/test`;
- `GET /api/searches/{id}` — поиск с `ai_profile_id` и `ai_profile_name`.

### AI-анализ объявлений

Ручной анализ и повторный анализ доступны всегда. Автоматический анализ новых
объявлений — отдельная опция (по умолчанию выключена), см. раздел
«Автоматический AI-анализ новых объявлений». Массового анализа накопленной базы
и автоматических повторов нет.

Хранение:

- одна запись `ai_analyses` на объявление (`listing_id UNIQUE`);
- повторный успешный анализ обновляет ту же запись через UPSERT;
- `profile_version` фиксирует версию профиля на момент анализа;
- `result_json` содержит только валидированный результат AI-2;
- при удалении объявления AI-запись удаляется каскадно;
- при удалении профиля AI-запись сохраняется, `profile_id` становится `NULL`,
  `profile_version` остаётся для справки.

Ручной анализ:

- `POST /api/listings/{avito_id}/ai-analysis` с `{"profile_id": ...}`;
- профиль берётся из поисков, которые нашли объявление;
- если объявление найдено несколькими поисками с разными профилями, API
  возвращает `ambiguous_profile` и список профилей — нужен явный выбор;
- можно явно выбрать любой активный профиль;
- используются текущие настройки AI Provider;
- SQLite-соединение закрывается до сетевого вызова, UPSERT выполняется в
  новом коротком соединении;
- если профиль изменился, отключён или удалён во время запроса, результат
  не сохраняется (`profile_changed` / `profile_disabled`);
- при любой ошибке AI предыдущий успешный результат остаётся без изменений;
- параллельный анализ одного объявления блокируется (`analysis_in_progress`).

API:

- `GET /api/listings/{avito_id}/ai-analysis` — текущий результат или `null`;
- `POST /api/listings/{avito_id}/ai-analysis` — выполнить/повторить анализ;
- `GET /api/ai/stats` — статистика (включая блок `auto`);
- `GET /api/settings/ai/auto` — настройки автоматического анализа;
- `PUT /api/settings/ai/auto` — сохранить настройки автоматического анализа;
- `GET /api/listings` — фильтры `ai_verdict`, `ai_score_min`,
  `ai_score_max`, `ai_analyzed`.

UI:

- в карточке объявления — блок AI-анализа с score, verdict, confidence,
  summary, факторами, рисками, рекомендацией, evidence, профилем, версией,
  моделью и датой;
- кнопки «Анализировать» / «Повторить анализ»;
- при ошибке показывается сообщение, предыдущий результат остаётся на экране;
- в списке объявлений — компактная колонка AI (score + verdict);
- фильтры по verdict, диапазону score и наличию анализа;
- на `/ai-profiles` — компактная статистика: проанализировано, средний score,
  без анализа, количество по каждому verdict и блок автоматического анализа
  (включён/выключен, проанализировано автоматически, ожидает анализа, ошибок).

### Автоматический AI-анализ новых объявлений

Опция по умолчанию **выключена**. Включается на `/settings` в разделе
«AI-провайдер» → «Автоматический анализ новых объявлений».

Настройки (`app_settings`):

| Ключ | По умолчанию | Назначение |
|---|---|---|
| `ai_auto_enabled` | `0` | включить автоматический анализ |
| `ai_auto_max_per_cycle` | `5` | максимум объявлений за один цикл (1–50) |
| `ai_auto_timeout_seconds` | `120` | таймаут одного анализа, сек (10–600) |
| `ai_auto_enabled_at` | — | момент включения; более ранние объявления не анализируются |
| `ai_auto_analyzed_total` | `0` | счётчик успешных автоматических анализов |
| `ai_auto_errors_total` | `0` | счётчик ошибок |
| `ai_auto_last_error` | — | текст последней ошибки (без секретов) |
| `ai_auto_last_run_at` | — | время последнего цикла |

Условия анализа объявления:

1. AI Provider настроен (`base_url` и `model` заданы);
2. объявление впервые найдено **после** `ai_auto_enabled_at`;
3. у объявления ещё нет записи в `ai_analyses`;
4. существует хотя бы один поиск с включённым AI-профилем.

Если подходящих поисков несколько, берётся профиль **первого поиска по ID**
(`ORDER BY sq.id ASC`). Это детерминированное правило только для автоматического
режима; ручной выбор профиля не изменился.

Момент запуска:

- сборщик Playwright никогда не обращается к AI;
- после завершения сбора и записи результатов в SQLite `Scheduler` вызывает
  `AutoAnalysisRunner.trigger()`;
- анализ выполняется в отдельном фоновом потоке `avito-ai-auto`, поэтому
  медленный провайдер не блокирует следующий сбор;
- `scheduler.py --once` выполняет один цикл синхронно перед выходом.

Защита от повторного анализа:

- запись в `ai_analyses` — единственный признак успешного анализа; при её
  наличии объявление больше не выбирается;
- `ai_analysis_service` держит блокировку на `avito_id`, поэтому ручной и
  автоматический анализ одного объявления не выполняются одновременно
  (`analysis_in_progress`);
- один цикл не запускается параллельно с другим (`cycle_in_progress`);
- ошибка AI не создаёт запись и не мешает следующему циклу; объявление
  остаётся в очереди и будет повторено при следующем сборе.

Ошибки (429, 503, timeout, авторизация, некорректный ответ) обрабатываются через
существующий `AIProviderError`: пишутся в `scheduler.log` с уровнем WARNING,
увеличивают `ai_auto_errors_total`, не останавливают планировщик и сбор.
API-ключ в логах не появляется (`ai_provider.sanitize_text`).

Telegram не меняется: автоматический анализ не создаёт сообщений, не отправляет
результат AI и не снимает подавление существующих фильтров.

### Обслуживание базы данных

На `/settings` есть отдельный блок «Обслуживание базы данных» с кнопкой
«Очистить базу». Очистка выполняется только после явного подтверждения в
модальном диалоге и только через Web UI; CLI-команды и автоматической очистки
нет.

Перед очисткой:

1. Проверяется, что планировщик не удерживает `avito_hunter.lock`.
2. Проверяется, что в `scan_history` нет записи со статусом `running`.
3. Создаётся резервная копия в `backups/` через SQLite Backup API
   (`Connection.backup`), а не простым копированием файла. Это учитывает WAL.
4. Очистка выполняется в одной транзакции `BEGIN IMMEDIATE`; при любой ошибке
   выполняется `ROLLBACK`.
5. До и после очистки выполняется `PRAGMA integrity_check`.

Очищаются только накопленные данные:

- `listings`;
- `price_history`;
- `listing_status_history`;
- `listing_searches`;
- `scan_history`;
- `ai_analyses`;
- `telegram_outbox`;
- `telegram_delivery_history`;
- `telegram_suppressed_events`.

Сохраняются:

- `search_queries` — URL, `enabled`, интервалы, `next_run_at`, `created_at`;
- `app_settings` — настройки приложения, Telegram, часовой пояс и AI-провайдер;
- `telegram_secrets` — зашифрованный Bot Token;
- `ai_secrets` — зашифрованный API Key AI-провайдера;
- `ai_profiles` — пользовательские AI-профили;
- Chat ID и имя бота (в `app_settings`).

У `search_queries` сбрасываются только `last_run_at`, `last_status` и
`last_error`. `scheduler_state` очищается, но файл блокировки работающего
процесса не удаляется и планировщик принудительно не завершается.

Если планировщик работает или обнаружен активный сбор, API возвращает `409` с
понятной ошибкой, а данные не изменяются. Повторная очистка пустой базы
безопасна и создаёт ещё одну резервную копию.

Результат очистки содержит путь к резервной копии, количество удалённых записей
по каждой таблице, число сброшенных поисков, число очищенных записей
`scheduler_state` и результат `PRAGMA integrity_check`.

### Резервное копирование

Для работающей WAL-базы используется SQLite Backup API, а не копирование
файла:

```python
source = sqlite3.connect("avito_hunter.db")
destination = sqlite3.connect("backups/avito_hunter_YYYYmmdd_HHMMSS.db")
source.backup(destination)
```

Каталог `backups/` содержит копии production-базы, включая:

- `avito_hunter_20261202_121453.db` — перед этапом Telegram-уведомлений;
- `avito_hunter_20261202_150717.db` — перед этапом обслуживания базы,
  исправления ссылок и вёрстки страницы «Поиски»;
- `avito_hunter_20261202_161000.db` — перед этапом объединения Web UI и
  Scheduler;
- `avito_hunter_20261202_192315_stage8_before.db` — перед этапом статусов,
  фильтрации Telegram и часового пояса;
- `avito_hunter_20261202_200510_stage9_before.db` — перед этапом headless и
  компактной истории Telegram;
- `avito_hunter_20261202_215556_ai1_before.db` — перед этапом AI-провайдера;
- `avito_hunter_20261202_224702_ai2_before.db` — перед этапом AI-профилей;
- `avito_hunter_20261202_235958_ai3_before.db` — перед этапом AI-анализов;
- `avito_hunter_20261203_005555_telegram4_before.db` — перед этапом индивидуальных Telegram-настроек.

Очистка базы автоматически создаёт ещё одну копию в `backups/` перед
удалением данных. Резервная копия проверяется через
`PRAGMA integrity_check` и переводится в режим `journal_mode=DELETE`, чтобы
оставаться одним самодостаточным файлом.

### Хранение и ротация (CP-2)

#### Логи

| Лог | Механизм | Предел |
|---|---|---|
| `scheduler.log` | `SafeRotatingFileHandler` | 5 МБ × 5 файлов, UTF-8 |
| `scheduler_collector.log` | ротация перед каждым сбором | 5 МБ × 5 файлов, UTF-8 |

`scheduler.log` пишет один процесс (приложение или standalone-планировщик).
`scheduler_collector.log` пишет только планировщик через stdout дочернего
процесса, поэтому ротация выполняется до запуска нового сборщика. Если файл
заблокирован (Windows) или каталог только для чтения, ротация пропускается,
запись продолжается — логи не теряются.

#### results/

Очистка удаляет только артефакты сборщика:

- `results/page_*.html`, `page_*.png`, `page_*.json`;
- `results/page.html`, `page.png`;
- `results/announcements.json`, `report.json`;
- `results/diagnostics/page_*.html`, `page_*.png`.

По умолчанию: хранить 7 дней, не более 5 ГБ. Сначала удаляются самые старые
файлы. Файлы моложе 5 минут и файлы активного сбора не удаляются. Отсутствие
каталога, заблокированные файлы и ошибки доступа не прерывают работу
приложения. Тестовые скриншоты (`stage8_*.png`) и любые другие файлы не
затрагиваются.

#### backups/

Автоматические копии (`<db>_YYYYmmdd_HHMMSS.db` и `..._<N>.db`) хранятся 30
дней, но всегда остаются минимум 3 последние. Дополнительно всегда
сохраняется самая свежая корректная копия. Копии с суффиксами
(`..._stage8_before.db`) считаются ручными и не удаляются. Удаление не
выполняется, если ни одна копия не проходит `PRAGMA quick_check`.

#### Настройки

Ключи `app_settings` (значения по умолчанию):

| Ключ | По умолчанию |
|---|---|
| `storage_results_retention_days` | 7 |
| `storage_results_max_bytes` | 5 ГБ |
| `storage_backups_retention_days` | 30 |
| `storage_backups_keep_last` | 3 |
| `storage_log_max_bytes` | 5 МБ |
| `storage_log_backup_count` | 5 |

Текущие значения пишутся в `scheduler.log` при старте и возвращаются
`GET /api/maintenance/status` в блоке `storage`.

#### Запуск очистки

- при старте приложения (lifespan);
- после очистки базы (`POST /api/maintenance/cleanup`);
- вручную: `POST /api/maintenance/prune`.

Одновременно выполняется только одна очистка (модульная блокировка);
повторный вызов возвращает `{"skipped": "in_progress"}`. Ошибки очистки
логируются и не останавливают сбор.

#### Управление из Web UI (CP-2.1)

На странице `/settings` есть блок «Хранение и ротация»:

- поля: размер лог-файла (МБ), число архивных логов, срок хранения `results/`
  (дней), максимальный объём `results/` (ГБ), срок хранения резервных копий
  (дней), минимум корректных копий;
- карточки состояния: размеры `scheduler.log` и `scheduler_collector.log`,
  число архивных логов, объём и число файлов `results/`, объём и число
  резервных копий, число корректных копий, время последнего обслуживания;
- кнопка «Выполнить обслуживание» с подтверждением и результатом
  (удалено файлов, освобождено байт, удалено копий, ошибки).

API:

- `GET /api/settings/storage` — текущие значения;
- `PUT /api/settings/storage` — сохранить (валидация на сервере, 422 при
  ошибке);
- `GET /api/maintenance/status` — прежние поля плюс `storage_state`;
- `POST /api/maintenance/prune` — выполнить обслуживание.

Применение:

- лимиты логов применяются сразу: `apply_log_settings()` обновляет
  `maxBytes`/`backupCount` существующего `RotatingFileHandler`, а
  `scheduler_collector.log` читает настройки перед каждым сбором;
- сроки и объёмы `results/`/`backups/` применяются при следующем
  обслуживании (старт, очистка базы или кнопка «Выполнить обслуживание»);
- время последнего обслуживания хранится в
  `app_settings.storage_last_maintenance_at`.

#### Пути по умолчанию

- `avito_db.DEFAULT_DB_PATH` — `<каталог проекта>/avito_hunter.db`;
- `--results-dir` — `<каталог проекта>/results`;
- `--diagnostics-dir` — `<каталог проекта>/results/diagnostics`;
- `--db-path` у сборщика — `<каталог проекта>/avito_hunter.db`.

Запуск из другого каталога не создаёт новую базу. Явно переданный
относительный путь (`--db data.db`) по-прежнему разрешается относительно
текущего рабочего каталога — это стандартная семантика CLI.

### Резервирование

- `is_reserved = true` — только при явном бейдже `Забронировано`/`Зарезервировано`.
- `is_reserved = false` — только при явном подтверждении отсутствия резервирования.
- `is_reserved = NULL` — статус неизвестен; отсутствие бейджа **не** считается доказательством отсутствия резервирования.
- `reserved_at` — первое обнаружение резервирования; при повторных переходах не перезаписывается.
- Переходы `false → true` и `true → false` пишутся в `listing_status_history`.
- Зарезервированные объявления остаются в базе, но исключаются из списка актуальных предложений.

### Доставка и готовность к отправке

- `shipping_available` — есть ли доставка: `true` при явных «Доставка от…», «Только доставка», «Авито Доставка», «Возможна доставка»; `false` при «Доставки нет», «Без доставки», «Не отправляю»; иначе `NULL`.
- `ready_to_ship` — отдельный признак готовности к отправке. В текущей разметке явных фраз «Готов к отправке»/«Отправлю сразу» не найдено, поэтому значение `NULL`, а не `false`.
- `shipping_text` — исходная найденная надпись о доставке.
- `shipping_available` и `ready_to_ship` обновляются независимо; готовность не выводится из факта доставки.

### Названия городов

Avito отдаёт название города в разных падежах: `alt` изображения карточки —
в именительном (`"<title>, Новокузнецк"`), видимый
`[data-marker="item-location"]` и `title` ссылки — часто в предложном
(`Новокузнецке`, `в Новокузнецке`). Сборщик сначала берёт `alt`, поэтому
новые объявления сохраняются в именительном падеже. Если `alt` нет, значение
из `item-location`/`title` проходит через `avito_db.normalize_location()` —
точный поиск по курируемому списку известных городов. Это не алгоритм
склонения: составные названия, дефисы, нестандартные окончания и неизвестные
значения возвращаются без изменений, чтобы не вывести заведомо неправильное
название.

Для уже сохранённых записей есть безопасная нормализация:

```powershell
# Предпросмотр: ничего не записывает
python avito_db.py --db avito_hunter.db normalize-locations --dry-run

# Применение: сначала создаёт резервную копию и JSON-отчёт,
# затем обновляет только известные предложные формы
python avito_db.py --db avito_hunter.db normalize-locations
```

Команда создаёт `backups/<db>_<timestamp>_normalize_locations.db` и
`backups/<db>_<timestamp>_normalize_locations.json` (пары `old` → `new`).
Корректные именительные значения не меняются. Массовую замену в production
базе следует выполнять только после проверки `--dry-run`.

### Тесты

```powershell
python tests\test_db.py
python tests\test_search_db.py
python tests\test_scheduler.py
python tests\test_web.py
python tests\test_integration.py
python tests\test_telegram.py
python tests\test_maintenance.py
python tests\test_dashboard_ui.py
python tests\test_dashboard_events.py
python tests\test_xhr_429_classification.py
python tests\test_dashboard_overview.py
python tests\test_dashboard_events_ui.py
python tests\test_searches_ui.py
python tests\test_searches_actions_ui.py
python tests\test_scheduler_ui.py
python tests\test_scheduler_manager.py
python tests\test_app_lifecycle.py
python tests\test_listing_status.py
python tests\test_listings_compact.py
python tests\test_listings_page.py
python tests\test_first_seen_display.py
python tests\test_location.py
python tests\test_telegram_filters.py
python tests\test_telegram_ai_score.py
python tests\test_timezone.py
python tests\test_ui_stage8.py
python tests\test_ui_ai_score.py
python tests\test_ui_theme.py
python tests\test_ui_shell.py
python tests\test_ui_pages.py
python tests\test_settings_page.py
python tests\test_headless.py
python tests\test_telegram_history_ui.py
python tests\test_ai_provider.py
python tests\test_ai_web.py
python tests\test_ai_ui.py
python tests\test_ai_profiles.py
python tests\test_ai_analysis.py
python tests\test_ai_profiles_web.py
python tests\test_ai_profiles_ui.py
python tests\test_ai_analyses.py
python tests\test_ai_analysis_service.py
python tests\test_ai_analyses_web.py
python tests\test_ai_analyses_ui.py
python tests\test_search_telegram_settings.py
python tests\test_search_telegram_web.py
python tests\test_search_telegram_ui.py
python tests\test_ai_auto.py
python tests\test_secret_store.py
python tests\test_storage_maintenance.py
python tests\test_storage_ui.py
```

Проверки A–H и миграция: 42/42 passed. Проверки I–Q (мультипоиск): 78/78 passed. Проверки планировщика A–L: 38/38 passed. Проверки Web API A–Q: 69/69 passed. Интеграционный аудит устойчивости: 34/34 passed. Telegram outbox A–T: 35/35 passed. Обслуживание базы A–I: 83/83 passed. Ссылки на главной A–D: 31/31 passed. Dashboard events A–F: 21/21 passed. Dashboard events UI A–C: 8/8 passed. Страница поисков A–D: 63/63 passed. Icon actions A–F: 27/27 passed. Планировщик UI A–C: 12/12 passed. SchedulerManager A–K: 38/38 passed. Integrated lifecycle A–M: 45/45 passed. Статусы объявлений A–H: 44/44 passed. Фильтрация Telegram A–O: 61/61 passed. Часовой пояс A–P: 84/84 passed. UI smoke Stage 8 (Playwright, временная БД): 30/30 passed. UI-1 темы A–K: 66/66 passed. UI-2 каркас A–L: 143/143 passed. Dashboard UI-3 A–P: 92/92 passed. Объявления UI-4 A–P: 122/122 passed. UI-5 страницы A–N: 76/76 passed. Настройки UI-6 A–P: 79/79 passed. XHR 429 A–J: 42/42 passed. Время обнаружения A–H: 26/26 passed. UI AI score A–F: 65/65 passed. Headless A–L: 39/39 passed. Компактная история Telegram A–H: 22/22 passed. AI adapter A–T: 45/45 passed. AI Web API A–L: 70/70 passed. AI UI A–H: 22/22 passed. AI profiles A–O: 47/47 passed. AI analysis schema A–R: 52/52 passed. AI profiles Web API A–N: 72/72 passed. AI profiles UI A–H: 14/14 passed. AI analyses A–M: 41/41 passed. AI analysis service A–N: 27/27 passed. AI analyses Web API A–P: 46/46 passed. AI analyses UI A–H: 21/21 passed. Per-search Telegram A–R: 37/37 passed. Per-search Telegram Web API A–H: 38/38 passed. Per-search Telegram UI A–D: 15/15 passed. Автоматический AI-анализ A–T: 112/112 passed. Секреты A–U: 132/132 passed. Хранение и ротация A–R: 87/87 passed. UI хранения A–J: 104/104 passed. Названия городов A–J: 126/126 passed. AI-балл в Telegram A–P: 75/75 passed. Тесты используют отдельные временные БД, fake runner, mock HTTP и подмену процессов; реальные запросы к Avito, Telegram и AI-провайдерам не выполняются.

Фикстуры:

- `tests/fixtures/listings_40.json` — 40 объявлений для базовых тестов;
- `tests/fixtures/search2_20.json` — 10 общих + 10 новых объявлений для второго поиска.

## Последний тестовый запуск (Уфа)

URL:

```text
https://www.avito.ru/ufa/bytovaya_elektronika?context=H4sIAAAAAAAA_wEmANn_YToxOntzOjE6InkiO3M6MTY6IlBpYklJbkxDZ25iQnFwcUYiO30WhPlwJgAAAA&localPriority=0&q=ax+%D1%80%D0%BE%D1%83%D1%82%D0%B5%D1%80+%D0%BD%D0%B0+%D0%B7%D0%B0%D0%BF%D1%87%D0%B0%D1%81%D1%82%D0%B8
```

Фактический результат:

- страниц с карточками: **1**;
- причина остановки: `no_next_page`;
- карточек в DOM: **40**;
- уникальных объявлений: **40**;
- дублей: **0**;
- пропущено: **0**;
- полных объявлений: **40/40**;
- primary-дат (`published_at`): **6/40**;
- кандидатов даты (включая JSON-LD): **7/40**;
- без любой даты: **33/40**;
- `title_count`: **40** из `<title>` (`document_title`);
- `page-title/count` элемент: **1** (не используется как primary);
- DOM: **40**, `count_mismatch`: **0**;
- зарезервировано: **6/40**;
- доставка доступна: **31/40**, явно нет: **0/40**, неизвестно: **9/40**;
- готовность к отправке: **0/40 true**, **40/40 unknown**;
- география: **Уфа, район, радиус**, `scope=regional`, `location_id=646600`, `federal=false`;
- сортировка `s=104` подтверждена;
- HTTP документа: **200** (в этом прогоне без промежуточного 439);
- XHR 429: **не обнаружен** в этом прогоне;
- проверка порядка дат: `partially_verified`, сравнимых пар **5**, нарушений **0**.

Примеры primary-дат:

| ID | `published_at_text` | `published_at` | Источник |
|---|---|---|---|
| `8554036500` | `3 дня назад` | `2026-11-29T00:00:00+05:00` | `item-date` |
| `8579193312` | `3 дня назад` | `2026-11-29T00:00:00+05:00` | `item-date` |
| `8653639990` | `3 дня назад` | `2026-11-29T00:00:00+05:00` | `item-date` |
| `8462744927` | `7 дней назад` | `2026-11-25T00:00:00+05:00` | `item-date` |

Дополнительный кандидат: `8338408929` — JSON-LD `validFrom=2026-11-09`, confidence `low`. Он сохранён в `date_candidates`, но **не** используется как primary `published_at`, потому что конфликтует с порядком сортировки.

Историческая проверка пагинации (до ограничения режима): на широкой категории удалось собрать 3 страницы по 50 карточек — 150 карточек, 147 уникальных, 3 дубля. Повторный живой запуск упёрся в HTTP 429 на странице 2; код корректно остановился. Поэтому текущий режим — **одна страница**, без обхода ограничения.

## Схема объявления

```json
{
  "id": "8554036500",
  "title": "Роутер TP-Link Archer AX53 Wi-Fi 6",
  "price": 1000,
  "price_text": "1 000 ₽",
  "currency": "RUB",
  "location": "Белгороде",
  "link": "https://www.avito.ru/belgorod/...",
  "description": "Роутер TP-Link Archer AX53 Wi-Fi 6...",
  "published_at": "2026-11-29T00:00:00+05:00",
  "published_at_text": "3 дня назад",
  "published_at_precision": "day",
  "published_at_source": "item-date",
  "published_at_confidence": "high",
  "date_candidates": [
    {
      "published_at": "2026-11-29T00:00:00+05:00",
      "text": "3 дня назад",
      "precision": "day",
      "source": "item-date",
      "confidence": "high"
    }
  ],
  "reserved": true,
  "reserved_text": "Забронировано",
  "shipping_available": true,
  "ready_to_ship": null,
  "shipping_text": "Доставка от 1 дня",
  "delivery_avito": true
}
```

Поля:

- `id` — `data-item-id` карточки (резервно — из `id`/ссылки);
- `title` — текст `[data-marker="item-title"]`;
- `price` — число из `meta[itemprop="price"]` (резервно — цифры из текста цены);
- `price_text` — отображаемая цена;
- `currency` — `RUB` из `meta[itemprop="priceCurrency"]`;
- `location` — сначала из `alt` изображения карточки (`"<title>, Новокузнецк"`, именительный падеж); если `alt` отсутствует или не совпадает с заголовком — из `[data-marker="item-location"]`; если пуст — из `title`-атрибута ссылки. Видимый `item-location` и `title` Avito часто отдают предложный падеж (`Новокузнецке`, `в Новокузнецке`), поэтому они используются только как резерв;
- `link` — абсолютная ссылка из `[data-marker="item-title"]`;
- `description` — `p` внутри `[class*="bottomBlock"]`;
- `published_at` — primary ISO-дата из **видимой** даты карточки; `null`, если видимой даты нет;
- `published_at_text` — исходный видимый текст Avito, например `3 дня назад`;
- `published_at_precision` — `minute`, `hour`, `day`, `week`, `month`, `year` или `null`;
- `published_at_source` — `item-date` для primary-даты или `null`;
- `published_at_confidence` — `high` для primary-даты или `null`;
- `date_candidates` — все найденные кандидаты, включая `json_ld.validFrom` с `confidence: low`;
- `reserved` — `true` при бейдже `Забронировано`/`Зарезервировано`, `false` только при явном подтверждении отсутствия, иначе `null`;
- `reserved_text` — исходная надпись о резервировании;
- `shipping_available` — `true`/`false`/`null` по явным признакам доставки;
- `ready_to_ship` — `true`/`false`/`null` по явным признакам готовности к отправке;
- `shipping_text` — исходная найденная надпись о доставке;
- `delivery_avito` — legacy-флаг наличия иконки Avito-доставки.

### О датах

Avito отдаёт дату как относительный текст в `[data-marker="item-date"]`. В проверенной разметке:

- у **6 из 40** карточек есть `[data-marker="item-date"]`;
- у **34 из 40** `dateInfoStep` пустой, а `datetime`, `title`, `aria-label` и другие атрибуты с датой отсутствуют;
- в JSON-LD найден один `validFrom=2026-11-09` для карточки `8338408929`; он сохранён как `date_candidates` с `confidence: low`, но не используется как primary `published_at`, потому что конфликтует с порядком сортировки.

Модуль сохраняет исходный текст и считает приблизительный `published_at`:

- `1 час назад` → время загрузки минус 1 час, точность `hour`;
- `1 минуту назад` → минус 1 минута, точность `minute`;
- `3 дня назад` → дата минус 3 дня, время нормализуется к 00:00 локального времени, точность `day`;
- `1 неделю назад` → минус 7 дней, точность `week`;
- `1 месяц назад` → минус 30 дней, точность `month`;
- `1 год назад` → минус 365 дней, точность `year`;
- `Сегодня`, `Вчера`, `Позавчера` → соответствующая дата, точность `day`;
- `12 ноября`, `12 ноября 2025`, `12.11.2025`, `2026-11-09` → абсолютная дата, точность `day`.

Это **не точная метка публикации**, а оценка по отображаемому тексту. Если дата не распознана, `published_at` остаётся `null`; исходный текст и кандидаты сохраняются.

### Проверка сортировки по датам

`date_verification` содержит:

- `status`: `verified`, `partially_verified`, `violations_found` или `insufficient_data`;
- `dated_cards` — карточки с primary-датой;
- `without_primary_date` — карточки без primary-даты;
- `comparable_pairs` — сколько соседних пар удалось сравнить;
- `violations` — найденные нарушения порядка;
- `coverage` — доля карточек с primary-датой;
- `low_confidence_candidates` — кандидаты, исключённые из проверки.

В текущем запуске: `partially_verified`, `dated_cards=6`, `comparable_pairs=5`, `violations=0`. `date_order_ok` равен `null`, потому что дат недостаточно для полноценной проверки; `true` выставляется только при статусе `verified`.

### Счётчик объявлений

В текущем запуске:

- `<title>`: **40 объявлений**;
- `[data-marker="page-title/count"]`: **1**;
- `[data-marker="item"]` в DOM: **40**.

Модуль использует число из `<title>` как primary `title_count` (`title_count_source=document_title`), а `page-title/count` сохраняет отдельно:

- `title_count_element_count`;
- `title_count_element_text`;
- `title_count_element_value`.

Поэтому `count_mismatch` считается как `40 - 40 = 0`, а не как `1 - 40 = -39`. Несогласованный элемент `page-title/count=1` фиксируется в `count_mismatch_note` и аудите, но не создаёт ложного вывода о потерянных объявлениях.

Исторический случай 43/39: в сохранённой странице `page-title/count` был 43, а DOM — 39; видимых 39, скрытых 0, следующей страницы нет, прокрутка не добавляла карточки. Это не ленивая загрузка; серверный счётчик и отрисованный DOM могут расходиться.

### География

В текущем запуске:

- URL path: `/ufa/`;
- селектор региона: `Уфа, район, радиус`;
- `location_id`: `646600` (из `slocation` в ссылке карточки);
- `scope`: `regional`;
- `federal_coverage_confirmed`: `false`.

Объявления из Белгорода, Калуги, Санкт-Петербурга и других городов появляются потому, что они доступны с доставкой в выбранный регион Уфа. Это **не** подтверждает федеральный охват: выбран именно регион Уфа, а не «Все регионы».

## Фактическая структура страницы

Проверено на тестовом URL **2026-12-02**.

| Элемент | Фактический селектор / признак |
|---|---|
| Карточка | `div[data-marker="item"]`, `data-item-id`, `id="i<id>"` |
| Контейнер выдачи | `[data-marker="catalog-serp"]` |
| Заголовок | `a[data-marker="item-title"]` |
| Ссылка | `href` у `[data-marker="item-title"]` |
| Цена | `[data-marker="item-price"]`, `meta[itemprop="price"]` |
| Валюта | `meta[itemprop="priceCurrency"]` |
| Местоположение | `img[alt]` (именительный падеж), резерв — `[data-marker="item-location"]` и `title` ссылки |
| Описание | `p` внутри `[class*="bottomBlock"]` |
| Дата | `[data-marker="item-date"]` |
| Резерв | бейдж `[class*="galleryBadge"]` с текстом `Забронировано` |
| Доставка Авито | `[data-marker="item-image"] svg[data-icon-name="delivery"]` |
| Следующая страница | `[data-marker="pagination-button/nextPage"]` |
| Счётчик в `<title>` | текст `<title>`, например `40 объявлений` |
| Элемент `page-title/count` | `[data-marker="page-title/count"]` — отдельный, может быть несогласован |
| JSON-LD дата | `script[type="application/ld+json"]` → `offers.offers[].validFrom` |

### Сортировка по дате

Фактическое меню:

- `[data-marker="sort/title"]` — кнопка «Сортировка»;
- `[data-marker="sort/dropdown"]` — выпадающее меню;
- `[data-marker="sort/custom-option(104)"]` — пункт «По дате».

После выбора «По дате» URL получает параметр:

```text
&s=104
```

Модуль устанавливает `s=104` программно, сохраняя остальные параметры URL. Проверка сортировки: в URL есть `s=104`, а на странице отображается «По дате». Дополнительно проверяется порядок дат на каждой странице.

### Пагинация (исследование, в текущем режиме не используется)

Фактический механизм:

- `[data-marker="pagination-button/nextPage"]` — ссылка на следующую страницу;
- URL следующей страницы содержит `p=2`, `p=3` и сохраняет `s=104`;
- на проверенной широкой выдаче — по 50 карточек на страницу.

Модуль фиксирует `next_page_url` в `page_1.json`, но **не переходит** на неё: `--max-pages` ограничен единицей. Это сделано потому, что Avito отвечает 429 на дальнейшие запросы, а обход ограничений не применяется.

## Статистика

Для каждой страницы и для всего запуска сохраняются:

- номер страницы;
- URL страницы;
- `cards_in_dom` — количество карточек в DOM;
- `visible_cards` / `hidden_cards` — видимые и скрытые карточки;
- `title_count` — число из `<title>` (`document_title`);
- `title_count_source` — `document_title` или `page-title/count`;
- `title_count_element_count` / `title_count_element_text` / `title_count_element_value` — отдельная статистика элемента `page-title/count`;
- `count_mismatch` — разница между primary `title_count` и DOM;
- `records` — количество записей до дедупликации;
- `extracted` — записи с `id`, `title`, `price`, `link`;
- `complete` — записи с `id`, `title`, `price`, `location`, `link`, `description`;
- `skipped` и `skipped_details` — карточки без обязательных полей и причины;
- `duplicates` и `duplicate_ids` — дубли, удалённые по ID;
- `with_published_at` — количество primary-дат;
- `with_date_candidate` — количество записей с любым кандидатом даты;
- `without_any_date` — количество записей без даты и кандидатов;
- `date_sources` — `item_date`, `json_ld_validFrom`, `none`;
- `date_verification` — статус, покрытие, сравнимые пары и нарушения;
- `newest_date_text` / `oldest_date_text` — крайние primary-даты;
- `date_order_ok` — `true` только при `verified`, `false` при нарушениях, `null` при частичной проверке;
- `http_status`, `initial_http_status`, `document_statuses`;
- `document_responses` / `api_responses` — статус, URL, тип ресурса и `received_at`;
- `http_429_observed` и `audit.http_429` — отдельная фиксация 429;
- `errors` — таймауты, отсутствие карточек, 429 и другие причины.

## Аудит предыдущих ошибок

### Почему было 43/39 и почему `title_count` был 1?

Исторический случай 43/39:

- `[data-marker="page-title/count"]` = **43**;
- `[data-marker="item"]` = **39**;
- видимых карточек = **39**;
- скрытых карточек = **0**;
- следующей страницы нет;
- после прокрутки количество не изменилось.

Это не ленивая загрузка и не скрытые карточки. Серверный счётчик и фактически отрисованный DOM могут расходиться: часть объявлений могла быть недоступна/удалена/служебной либо выдача изменилась между формированием счётчика и рендером. Модуль не добавляет недостающие карточки.

Текущий случай 40/40:

- `<title>` = **40 объявлений**;
- `[data-marker="page-title/count"]` = **1**;
- `[data-marker="item"]` = **40**.

Старая логика брала `page-title/count` как primary и получала `1`. Теперь primary `title_count` берётся из `<title>` (40), а `page-title/count` сохраняется отдельно как `title_count_element_value=1`. Поэтому `count_mismatch=0`, а не `-39`. Несогласованность элемента фиксируется в `count_mismatch_note` и аудите.

### Откуда HTTP 439 при `blocked: false`?

На странице 1 в одном запуске было два ответа основного документа:

```text
439 → 200
```

`page.goto()` возвращал первый ответ (439), но затем основной документ отдавал 200, и карточки успешно рендерились. Поэтому 439 — **промежуточный ответ**, а не финальная блокировка. Модуль теперь сохраняет:

- `initial_http_status`;
- `http_status` (финальный ответ);
- `document_statuses`;
- `document_responses` со `status`, `url`, `resource_type` и `received_at`;
- `http_439_observed`;
- `http_439_interpretation`.

Решение о блокировке принимается по финальному статусу и фактическому содержимому. 439 сам по себе не объявляется блокировкой.

### HTTP 429 — это уже ограничение

В федеральном прогоне документ отдал `200`, но XHR `/web/2/ft` вернул `429`; в текущем уфимском прогоне 429 не было. Модуль:

- сохранил `status`, `url`, `resource_type` и `received_at` в `api_responses`;
- записал `http_429_observed=true` и `audit.http_429`;
- **не выполнял** повторных запросов;
- сохранил уже отрисованные 40 карточек.

Если 429 приходит на основной документ, сбор останавливается. Если 429 приходит на XHR, но документ 200 и карточки есть, данные сохраняются, а ограничение фиксируется отдельно. Обход не применяется.

**Классификация XHR 429.** Отдельный XHR/fetch 429 — это диагностическое
предупреждение, а не фатальная ошибка сбора. Он попадает в `warnings`
страницы, а в `scan_history.errors` сохраняется с префиксом
`warning: XHR/fetch returned 429; no retry attempted`. Статус сбора остаётся
`success`, если документ загрузился и карточки извлечены. Если из-за
вспомогательного запроса не получены необходимые данные (например,
`cards did not appear`), это остаётся настоящей ошибкой. Dashboard
показывает успешный сбор с предупреждением жёлтым бейджем «предупреждение»
рядом с зелёным «успех», а не красной ошибкой; история сохраняет `success`
и диагностический текст. Старые записи с исходным текстом
`XHR/fetch returned 429; no retry attempted` классифицируются так же, без
переписывания истории.

### Дубли между страницами

На широкой выдаче страница 3 может начинаться с карточек, которые уже были в конце страницы 2: лента, отсортированная по дате, сдвигается между запросами. В проверенном запуске было 3 таких ID. Модуль удаляет дубли по `data-item-id`, сохраняя `duplicates` и `duplicate_ids` в статистике.

### Теряются ли карточки при загрузке/прокрутке?

Модуль ждёт появления `[data-marker="item"]`, затем дополнительное время. В проверенной выдаче прокрутка не добавляла карточек, скрытых карточек не было. Для диагностики сохраняются `visible_cards` и `hidden_cards`; если карточки не появились, страница сохраняется, а в `errors` пишется причина.

## Обработка блокировок и ошибок

Модуль останавливается и возвращает код `2`, если:

- финальный HTTP-статус основного документа `401`, `403` или `429`;
- URL содержит `captcha`, `blocked`, `firewall` или `/login`;
- в видимом тексте найдены характерные фразы блокировки/CAPTCHA;
- найдены видимые элементы CAPTCHA;
- карточек нет и есть признаки требования авторизации.

При блокировке сохраняются HTML, PNG и JSON с `blocked: true` и `block_reason`. Обход защиты не выполняется.

Если карточек нет, но признаков блокировки не найдено, модуль сохраняет артефакты, пишет `missing_selectors` и возвращает код `5`.

### Коды возврата

| Код | Значение |
|---|---|
| `0` | Успешно, объявления извлечены |
| `2` | Блокировка, CAPTCHA, 429 основного документа или требование авторизации |
| `3` | Таймаут навигации/ожидания |
| `4` | Ошибка Playwright |
| `5` | Карточки не найдены, структура отличается |
| `130` | Прервано пользователем |

## Секреты

Все секреты хранятся в одной SQLite-базе. Отдельных файлов мастер-ключей,
системных хранилищ ключей, Docker Secrets и внешних сервисов нет. Единственный
поддерживаемый формат — конверт `AHSE`.

### Структура

| Таблица | Содержимое |
|---|---|
| `secret_settings` | одна строка `id = 1`: `app_password`, `kdf_salt`, `kdf_iterations`, `format_version`, `created_at`, `updated_at` |
| `telegram_secrets` | `bot_token` в конверте AES-256-GCM |
| `ai_secrets` | `api_key` в конверте AES-256-GCM |

Пароль приложения генерируется случайно (`secrets.token_urlsafe(32)`) при
первом запуске и хранится в `secret_settings` в открытом виде — иначе
приложение не смогло бы расшифровать секреты без участия пользователя.
Пароль никогда не выводится в API, HTML и логи.

### Шифрование

- ключ: PBKDF2-HMAC-SHA256(`app_password`, `kdf_salt`, `kdf_iterations`) → 32 байта;
- алгоритм: AES-256-GCM, уникальный случайный nonce (12 байт) на каждое значение;
- конверт: `b"AHSE" | version(1) | nonce(12) | ciphertext + tag(16)`;
- AAD привязан к логическому имени секрета (`telegram:bot_token`, `ai:api_key`),
  поэтому конверт нельзя переставить между таблицами;
- при расшифровке проверяется тег GCM: повреждённое или подменённое значение
  даёт `SecretDecryptionError`, а не «мусор».

### Важное ограничение

Пароль и зашифрованные секреты лежат в **одной и той же** базе. Любой, кто
получил полную копию файла SQLite, может прочитать пароль и расшифровать все
секреты. Шифрование защищает от частичной утечки (дамп отдельной таблицы,
лог, просмотр базы в DB Browser, резервная копия без `secret_settings`) и
обеспечивает контроль целостности, но **не защищает от кражи всей базы**.
Не следует описывать этот механизм как защиту от компрометации сервера.

### Неподдерживаемый формат

Если в `telegram_secrets` или `ai_secrets` лежит значение без префикса `AHSE`
(старый формат, повреждённая запись, чужая база), приложение не считает секрет
настроенным:

- `secret_store.get_secret()` бросает `SecretFormatError`;
- `get_telegram_settings()` / `get_ai_settings()` возвращают
  `token_status` / `api_key_status` = `unreadable` и
  `token_configured` / `api_key_configured` = `false`;
- Web API отвечает `409` с понятным сообщением, а не `500`;
- в интерфейсе показывается «Сохранённый секрет повреждён или имеет
  неподдерживаемый формат. Введите значение заново.»

Автоматической миграции старых форматов нет: значение нужно ввести заново.

### API модуля

Все операции идут через `secret_store.py`:

`ensure_initialized`, `has_settings`, `get_password`, `set_password`,
`get_secret`, `set_secret`, `delete_secret`, `secret_exists`, `list_secrets`.

`web_app.py`, `telegram_notifier.py`, `ai_provider.py` и остальные модули
криптографию не дублируют.

## Ограничения

- Одна страница за запуск.
- Нет пагинации и параллельного сбора; планировщик выполняет поиски последовательно.
- Chromium по умолчанию работает в `headless=True`; видимое окно включается только явным `--show-browser` и не включается автоматически при ошибках.
- Диагностические HTML/PNG сохраняются в `results/` и `results/diagnostics/`; оба каталога исключены из Git.
- История Telegram ограничена по высоте 380 px и прокручивается внутри блока; пагинация истории не добавлялась.
- AI-3 реализует ручной анализ и повторный анализ с сохранением; автоматический анализ при появлении объявления, фоновые повторы, массовый анализ, история результатов и AI-уведомления Telegram не реализованы.
- Для каждого объявления хранится одна актуальная запись `ai_analyses`; успешный повторный анализ обновляет её, неудачный — не меняет.
- Результат теста профиля (`/ai-profiles`) не сохраняется; сохраняется только ручной анализ объявления из его карточки.
- Цена не передаётся в AI и не оценивается; ценовые критерии будут отдельным этапом.
- `insufficient_data` — отдельный вердикт о нехватке данных; балл при нём не занижается искусственно.
- Текст объявления передаётся как недоверенные данные; приложение валидирует формат ответа, но не может гарантировать безошибочность модели.
- `/models` не является обязательным: если сервер его не поддерживает, модель указывается вручную.
- Некоторые OpenAI Compatible серверы не поддерживают `temperature` или `max_tokens`; в этом случае возвращается ошибка провайдера без скрытых повторных запросов с изменёнными параметрами.
- JSON Schema и Structured Outputs не предполагаются обязательными; их поддержка будет учитываться отдельно при развитии анализатора.
- API Key AI-провайдера, как и Telegram Bot Token, хранится в SQLite в конверте AES-256-GCM; ключ шифрования производится из пароля приложения, который лежит в той же базе (см. раздел «Секреты»).
- Нет stealth-плагинов, подмены User-Agent/Canvas/WebGL, прокси и CAPTCHA-solving.
- Модуль не авторизуется и не открывает скрытые разделы.
- Селекторы привязаны к фактической разметке Avito на дату проверки и могут измениться.
- `published_at` для относительных дат — приблизительная оценка; исходный текст всегда сохраняется.
- Видимая дата есть не у всех карточек: в текущем запуске 6/40. Для остальных `published_at=null`; JSON-LD `validFrom` хранится только как low-confidence candidate.
- `reserved` и `delivery_avito` — найденные DOM-признаки, а не гарантия фактического состояния товара.
- `is_reserved = NULL` и `shipping_available = NULL` остаются `NULL` в SQLite; для отображения считаются `false`. Отсутствие бейджа/иконки не записывается как `false`.
- `ready_to_ship` в текущей разметке не обнаружен: у всех 50 объявлений `NULL`, а не `false`.
- `shipping_text` может быть `NULL`, если доставка подтверждена только иконкой без текстовой надписи.
- Фильтры Telegram применяются только к `new_listing`; `price_drop`, `reservation`, `search_error` и `http_429` не фильтруются.
- Индивидуальные настройки поиска применяются только к `new_listing`; глобальные `telegram_enabled` и `telegram_notify_new` имеют приоритет.
- Подавление `new_listing` окончательное: изменение настроек не отправляет ранее подавленные объявления; ручной AI-анализ после `ai_unanalyzed_policy=skip` не вызывает отложенную отправку.
- Одно объявление даёт максимум одно `new_listing`-уведомление независимо от числа связанных поисков.
- Часовой пояс влияет только на отображение в Web UI; SQLite, `next_run_at`, интервалы и сравнение времени Scheduler остаются в UTC.
- Сырые строки `scheduler.log` и `scheduler_collector.log` не преобразуются: это текстовый журнал, а не структурированные временные метки Web UI.
- Начальные статусы новых объявлений пишутся в `listing_status_history` с `old_value=null`; `scan_history.status_changes` считает только переходы уже существующих объявлений.
- При 429 основного документа сбор останавливается; XHR 429 фиксируется без повторных запросов.
- Web UI реализован локально; Telegram-уведомления отправляются через Bot API.
- Не реализованы команды Telegram-бота, управление через Telegram, групповые сводки и изображения объявлений.
- Планировщик не делает автоматических повторов после ошибки и не запускает поиски параллельно.
- Нет Docker, облачного сервера и удалённого доступа к Web UI.
- `python app.py` запускает uvicorn с одним worker; несколько workers не
  допускаются, чтобы не запускать несколько Scheduler.
- Очистка базы доступна только через Web UI и требует явного подтверждения;
  CLI-команды и автоматической очистки нет.
- Очистка блокируется, пока работает планировщик или сборщик; файл блокировки
  работающего процесса не удаляется.
- После аварийного завершения планировщика состояние может отображаться как `unknown`; это явный статус, а не выдуманное «работает».
- Остановка standalone-планировщика ждёт текущий сбор до 30 секунд, затем завершает процесс сборщика. В integrated-режиме `SchedulerManager.stop()` ждёт до `--timeout-seconds` (по умолчанию 180 с), затем завершает дерево процессов сборщика.

## Проверка

```powershell
python -m py_compile public_search_probe.py avito_db.py maintenance.py scheduler.py scheduler_manager.py web_app.py app.py
node --check static/js/app.js
python tests\test_db.py
python tests\test_search_db.py
python tests\test_scheduler.py
python tests\test_web.py
python tests\test_integration.py
python tests\test_telegram.py
python tests\test_maintenance.py
python tests\test_dashboard_ui.py
python tests\test_dashboard_events.py
python tests\test_xhr_429_classification.py
python tests\test_dashboard_overview.py
python tests\test_dashboard_events_ui.py
python tests\test_searches_ui.py
python tests\test_searches_actions_ui.py
python tests\test_scheduler_ui.py
python tests\test_scheduler_manager.py
python tests\test_app_lifecycle.py
python tests\test_listing_status.py
python tests\test_listings_compact.py
python tests\test_listings_page.py
python tests\test_first_seen_display.py
python tests\test_location.py
python tests\test_telegram_filters.py
python tests\test_telegram_ai_score.py
python tests\test_timezone.py
python tests\test_ui_stage8.py
python tests\test_ui_ai_score.py
python tests\test_ui_theme.py
python tests\test_ui_shell.py
python tests\test_ui_pages.py
python tests\test_settings_page.py
python tests\test_headless.py
python tests\test_telegram_history_ui.py
python tests\test_ai_provider.py
python tests\test_ai_web.py
python tests\test_ai_ui.py
python tests\test_ai_profiles.py
python tests\test_ai_analysis.py
python tests\test_ai_profiles_web.py
python tests\test_ai_profiles_ui.py
python tests\test_ai_analyses.py
python tests\test_ai_analysis_service.py
python tests\test_ai_analyses_web.py
python tests\test_ai_analyses_ui.py
python tests\test_search_telegram_settings.py
python tests\test_search_telegram_web.py
python tests\test_search_telegram_ui.py
python public_search_probe.py --search-id 1
python public_search_probe.py --search-id 1 --show-browser
python avito_db.py --db avito_hunter.db search-list
python avito_db.py --db avito_hunter.db report
python scheduler.py --status
python scheduler.py --dry-run
python app.py --help
python app.py
python app.py --show-browser
```

`python app.py` запускает Web UI и встроенный Scheduler на `http://127.0.0.1:8000` и работает до Ctrl+C. `python web_app.py` остаётся режимом «только Web UI».

Ожидаемый результат на текущем уфимском URL: 1 страница, 40 карточек, 40 уникальных объявлений, 6 primary-дат, 7 кандидатов даты, `title_count=40` из `<title>`, `page-title/count=1` отдельно, `scope=regional`, остановка `no_next_page`. Точные числа зависят от момента запуска и сохраняются в `results/report.json`.

Исторический отчёт production-базы после первых двух поисков: 50 listings, 9 зарезервированных, 41 актуальных (включая неизвестные), 1 явно незарезервированное, 40 с неизвестным резервированием, 37 с доставкой, 0 готовых к отправке, 2 поиска, 60 связей, 10 объявлений в двух поисках, 0 без связи, `telegram_outbox=0`, `telegram_delivery_history=0`. Текущая production-база выросла после последующих запусков планировщика; её фактические счётчики смотрите через `python avito_db.py --db avito_hunter.db report`. Тесты A–H: 42/42 passed; I–Q: 78/78 passed; планировщик A–L: 38/38 passed; Web API A–Q: 69/69 passed; интеграционный аудит: 34/34 passed; Telegram outbox A–T: 35/35 passed; обслуживание базы A–I: 82/82 passed; ссылки на главной A–C: 19/19 passed; dashboard events A–F: 21/21 passed; dashboard events UI A–C: 8/8 passed; страница поисков A–D: 63/63 passed; icon actions A–F: 27/27 passed; SchedulerManager A–K: 38/38 passed; integrated lifecycle A–M: 45/45 passed; планировщик UI A–C: 12/12 passed; статусы A–H: 44/44 passed; фильтрация Telegram A–O: 61/61 passed; часовой пояс A–P: 84/84 passed; UI smoke Stage 8: 25/25 passed; headless A–L: 28/28 passed; компактная история Telegram A–H: 22/22 passed; AI adapter A–T: 45/45 passed; AI Web API A–L: 70/70 passed; AI UI A–H: 22/22 passed; AI profiles A–O: 47/47 passed; AI analysis schema A–R: 52/52 passed; AI profiles Web API A–N: 72/72 passed; AI profiles UI A–H: 14/14 passed; AI analyses A–M: 41/41 passed; AI analysis service A–N: 27/27 passed; AI analyses Web API A–P: 46/46 passed; AI analyses UI A–H: 21/21 passed; per-search Telegram A–R: 37/37 passed; per-search Telegram Web API A–H: 38/38 passed; per-search Telegram UI A–D: 15/15 passed.

Миграция Stage 8 проверена на копии production-базы, созданной через SQLite Backup API: `init_db()` дважды подряд не изменил счётчики `listings`, `price_history`, `listing_status_history`, `scan_history`, `search_queries`, `listing_searches`, `app_settings`, `telegram_secrets`, `telegram_outbox`, `telegram_delivery_history`; создана таблица `telegram_suppressed_events`; `PRAGMA integrity_check = ok`; настройки Telegram и выбранный часовой пояс сохранены. Резервная копия перед этапом: `backups/avito_hunter_20261202_192315_stage8_before.db`.

Перед этапом headless/компактной истории создана ещё одна резервная копия через SQLite Backup API: `backups/avito_hunter_20261202_200510_stage9_before.db`, `PRAGMA integrity_check = ok`. Схема SQLite на этом этапе не менялась; счётчики production-базы до и после совпадают (см. отчёт этапа).

Перед этапом AI-провайдера создана резервная копия `backups/avito_hunter_20261202_215556_ai1_before.db` через SQLite Backup API, `PRAGMA integrity_check = ok`. Добавлена только таблица `ai_secrets`; существующие таблицы и настройки не менялись.

Перед этапом AI-профилей создана резервная копия `backups/avito_hunter_20261202_224702_ai2_before.db` через SQLite Backup API, `PRAGMA integrity_check = ok`. Добавлены таблица `ai_profiles` и колонка `search_queries.ai_profile_id`; существующие данные не менялись.

Перед этапом AI-анализов создана резервная копия `backups/avito_hunter_20261202_235958_ai3_before.db` через SQLite Backup API, `PRAGMA integrity_check = ok`. Добавлена таблица `ai_analyses`; существующие данные не менялись.

Перед этапом индивидуальных Telegram-настроек создана резервная копия `backups/avito_hunter_20261203_005555_telegram4_before.db` через SQLite Backup API, `PRAGMA integrity_check = ok`. Добавлены колонки `search_queries.telegram_enabled`, `ai_filter_enabled`, `ai_min_score`, `ai_allowed_verdicts`, `ai_unanalyzed_policy`; существующие данные не менялись.

`--max-pages` больше 1 будет ограничен единицей. Если 429 приходит на основной документ, сбор останавливается; XHR 429 фиксируется без повторов. Повторяйте запуск после паузы, а не учащайте запросы.
