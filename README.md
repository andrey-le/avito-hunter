# Avito Hunter

Avito Hunter — локальная система мониторинга объявлений Avito. Позволяет
создавать поисковые запросы, автоматически отслеживать новые объявления и
изменения предложений, анализировать объявления с помощью AI и получать
уведомления в Telegram.

- Python-приложение с локальным Web UI.
- SQLite для хранения данных.
- Chromium + Playwright для сбора публичной выдачи.
- Работает на Windows, Linux и macOS.
- Docker не обязателен, но поддерживается (Linux amd64/arm64).
- Основной способ запуска — `python app.py`.

## Возможности

### Мониторинг объявлений

- несколько независимых поисков;
- индивидуальный интервал каждого поиска;
- случайное отклонение интервала опроса (настраивается в «Экспериментальных»);
- пауза при CAPTCHA: следующий запуск поиска откладывается на заданное время
  (настраивается в «Экспериментальных»);
- автоматический планировщик;
- ручной запуск поиска;
- сбор новых объявлений;
- история изменения цен;
- отслеживание резервирования и доставки;
- определение города;
- список объявлений с фильтрами, сортировкой и пагинацией;
- карточка объявления с историей;
- дата публикации из поисковой выдачи; приблизительная дата помечается `~`;
- работа через HTTP/HTTPS/SOCKS5-прокси с ручным и автоматическим
  переключением.

### AI-анализ

- OpenAI Compatible API;
- поддержка облачных и локальных AI-серверов;
- DeepSeek, OpenAI, Ollama, LM Studio, llama.cpp, vLLM и другие совместимые
  решения;
- пользовательские AI-профили с собственными критериями оценки;
- ручной анализ и повторный анализ;
- автоматический анализ новых объявлений;
- фильтрация Telegram-уведомлений по AI-оценке и вердикту.

### Telegram

- уведомления о новых объявлениях;
- уведомления об изменении цены;
- уведомления о резервировании;
- уведомления об ошибках и HTTP 429;
- фильтрация уведомлений;
- индивидуальные настройки для каждого поиска;
- очередь отправки и история доставки;
- AI-оценка в уведомлении, если анализ уже доступен;
- работа через прокси из существующего списка (HTTP, HTTPS, SOCKS5) с
  автоматическим или ручным выбором.

### Управление и обслуживание

- Web Dashboard;
- история запусков;
- состояние планировщика;
- светлая и тёмная темы;
- настройка часового пояса;
- Super-Debug — расширенная диагностика браузера (настраивается в
  «Экспериментальных»);
- шифрование секретов;
- резервное копирование SQLite;
- полный экспорт и импорт установки;
- ротация логов и очистка старых результатов.

## Как работает система

1. Пользователь создаёт поисковые запросы в Web UI.
2. Scheduler проверяет расписание и последовательно запускает просроченные
   поиски.
3. Collector открывает публичную выдачу Avito через Chromium и Playwright.
4. Найденные объявления сохраняются в SQLite.
5. Система определяет новые объявления, изменения цены и статусов.
6. При включённом AI-анализе объявления передаются настроенному
   AI-провайдеру.
7. Telegram Notifier обрабатывает очередь уведомлений с учётом фильтров.
8. Пользователь наблюдает за результатами в Web UI.

```mermaid
flowchart LR
    U[Пользователь] --> W[Web UI]
    W --> DB[(SQLite)]
    W --> S[Scheduler]
    S --> DB
    S --> C[Collector<br/>Chromium + Playwright]
    C --> A[Avito]
    C --> DB
    S --> AI[AI Provider]
    AI --> DB
    S --> T[Telegram]
    T --> DB
```

Важно:

- Web UI и Scheduler работают в одном приложении.
- Collector запускается отдельным дочерним процессом.
- SQLite — основное постоянное хранилище.
- AI и Telegram — дополнительные интеграции.
- При недоступности AI или Telegram основной сбор не прекращается.

## Скриншоты

Актуальные скриншоты интерфейса:

### Dashboard

![Dashboard](docs/images/dashboard.png)

### Объявления

![Список объявлений](docs/images/listings.png)

### Поиски

![Управление поисками](docs/images/searches.png)

### AI-профили

![AI-профили](docs/images/ai-profiles.png)

### Настройки

![Настройки](docs/images/settings.png)

## Требования

- Python 3.11+.
- Playwright.
- Chromium, устанавливаемый через Playwright.
- SQLite (встроен в Python).
- Рекомендуемые ОС: Windows 10/11, Debian/Ubuntu Linux, macOS.

## Установка

Репозиторий проекта (приватный, доступ по SSH):

```text
git@github.com:andrey-le/avito-hunter.git
```

Если SSH-ключ ещё не добавлен в GitHub, настройте его и проверьте доступ:
`ssh -T git@github.com`.

### Windows PowerShell

```powershell
git clone git@github.com:andrey-le/avito-hunter.git
cd avito-hunter

py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m playwright install chromium
```

#### Если PowerShell запрещает выполнение `Activate.ps1`

При политике выполнения `Restricted` или `AllSigned` активация виртуального
окружения завершается ошибкой:

```text
.\.venv\Scripts\Activate.ps1 : File C:\...\Activate.ps1 cannot be loaded
because running scripts is disabled on this system.
```

Разрешите выполнение скриптов только для текущего окна PowerShell и повторите
активацию:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

**Важно:**

- `-Scope Process` ограничивает изменение текущим процессом PowerShell.
- Системная политика выполнения скриптов не изменяется.
- После закрытия окна PowerShell временное разрешение перестаёт действовать.
- Повторно создавать виртуальное окружение или устанавливать зависимости не
  требуется.

#### Если установка зависимостей завершается ошибкой PermissionError

В некоторых конфигурациях Windows pip может не иметь возможности записывать
временные файлы в собственный кэш. В результате появляется ошибка вида:

```text
PermissionError: [Errno 13] Permission denied:
C:\Users\<username>\AppData\Local\pip\cache\http-v2\...
```

В этом случае повторите установку с отключённым кэшированием:

```powershell
python -m pip install -r requirements.txt --no-cache-dir --disable-pip-version-check
```

Параметр `--no-cache-dir` отключает использование кэша pip. Пакеты будут
скачиваться заново, поэтому установка может занять больше времени.

После установки рекомендуется проверить зависимости:

```powershell
python -m pip check
```

**Важно:**

- Не использовать `--no-cache-dir` как обязательный параметр обычной установки.
- Не рекомендовать отключать антивирус или защиту Windows.
- Не изменять права доступа к системным каталогам без необходимости.
- Это решение для конкретной ошибки записи в кэш pip, а не универсальное
  исправление сетевых проблем.

### Linux

```bash
git clone git@github.com:andrey-le/avito-hunter.git
cd avito-hunter

python3 -m venv .venv
source .venv/bin/activate

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m playwright install --with-deps chromium
```

`--with-deps` устанавливает системные библиотеки Chromium. На Debian/Ubuntu
это делается автоматически; на других дистрибутивах пакеты ставятся вручную.
На Alpine (musl) Chromium от Playwright не запускается.

### macOS

```bash
git clone git@github.com:andrey-le/avito-hunter.git
cd avito-hunter

python3 -m venv .venv
source .venv/bin/activate

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m playwright install chromium
```

Если Gatekeeper блокирует скачанный браузер:

```bash
xattr -dr com.apple.quarantine ~/Library/Caches/ms-playwright
```

## Быстрый запуск

Если виртуальное окружение уже создано (см. «Установка»), приложение можно
запустить без ручной активации `.venv`.

Linux/macOS:

```bash
./start.sh
```

Windows:

```bat
start.bat
```

Аргументы передаются как есть:

```bash
./start.sh --port 8080
./start.sh --data-dir ./data --no-scheduler
```

```bat
start.bat --port 8080
start.bat --data-dir .\data --no-scheduler
```

Скрипты не создают и не изменяют окружение, настройки, БД и каталоги данных.
Если `.venv` отсутствует, они показывают команды установки и завершаются с
кодом 1. Код завершения приложения передаётся вызывающей оболочке.

## Запуск

Основная команда:

```bash
python app.py
```

После запуска откройте:

```text
http://127.0.0.1:8000
```

`python app.py` запускает Web UI и Scheduler одновременно. По умолчанию сервер
слушает только `127.0.0.1:8000`.

### Ключи `app.py`

| Аргумент | По умолчанию | Назначение |
|---|---|---|
| `--host` | `127.0.0.1` | Адрес Web UI |
| `--port` | `8000` | Порт Web UI |
| `--db` | `avito_hunter.db` | Путь к SQLite (приоритет над `--data-dir`) |
| `--data-dir` | — | Единый каталог данных: БД, логи, `results/`, `backups/` |
| `--delay-seconds` | `15` | Пауза между сборами |
| `--poll-seconds` | `30` | Пауза при пустой очереди |
| `--timeout-seconds` | `180` | Таймаут одного сбора |
| `--log-file` | `scheduler.log` | Лог планировщика |
| `--collector-log-file` | `scheduler_collector.log` | Лог сборщика |
| `--results-dir` | `results` | Каталог HTML, PNG и JSON |
| `--diagnostics-dir` | `results/diagnostics` | Диагностика ошибок и блокировок |
| `--stop-file` | `scheduler.stop` | Файл запроса остановки |
| `--no-scheduler` | выключено | Запустить только Web UI |
| `--show-browser` | выключено | Диагностический режим: показать окно Chromium |

Полный список с описаниями: `python app.py --help`.

### Примеры

Другой порт:

```bash
python app.py --port 8080
```

Другой адрес. В Web UI нет аутентификации, поэтому по умолчанию используется
только loopback; не открывайте интерфейс в сеть без необходимости:

```bash
python app.py --host 0.0.0.0 --port 8080
```

Только Web UI, без планировщика:

```bash
python app.py --no-scheduler
```

Диагностический режим с видимым окном Chromium:

```bash
python app.py --show-browser
```

Данные в отдельном каталоге:

```bash
python app.py --data-dir ./data
```

### Остановка

`Ctrl+C`. Текущий сбор завершается в пределах `--timeout-seconds`, затем
приложение останавливает планировщик, обновляет состояние и освобождает
блокировку. Если блокировка уже занята другим экземпляром, `app.py`
завершается с кодом 2. В стандартном режиме браузер работает headless, окно
Chromium не появляется.

### Отдельные режимы

Исторические команды сохранены для диагностики:

```bash
python web_app.py            # только Web UI
python scheduler.py          # отдельный планировщик
python scheduler.py --once   # один цикл и выход
python scheduler.py --status # состояние расписания
python scheduler.py --dry-run
```

У `scheduler.py` те же ключи данных, логов и таймаутов, что у `app.py`:
`--data-dir`, `--db`, `--delay-seconds`, `--poll-seconds`,
`--timeout-seconds`, `--log-file`, `--collector-log-file`, `--results-dir`,
`--diagnostics-dir`, `--show-browser`. Полный список — `python scheduler.py
--help`.

В обычной работе используйте `python app.py`.

## Запуск через Docker

Docker — необязательный способ запуска для Linux x86_64 и ARM64. Обычный
запуск через `./start.sh` продолжает работать.

Требования: Docker Engine и Docker Compose v2. Образ основан на
`python:3.12-slim-bookworm`; Chromium и его системные библиотеки ставятся
внутри образа, версия браузера соответствует установленному Playwright.

Проверено на Linux AMD64 (Kali Linux) и ARM64 (OpenWrt, Banana Pi R4):
сборка, запуск, Chromium/Playwright и сохранность данных в `/data`.

### Поддерживаемые архитектуры

- `linux/amd64` (x86_64);
- `linux/arm64` (aarch64).

Один `Dockerfile` и один `docker-compose.yml` используются для обеих
архитектур: базовый образ и Chromium Playwright имеют сборки для amd64 и
arm64, платформа в Dockerfile и Compose не фиксируется.

Сборка под текущую архитектуру:

```bash
docker compose build
```

Сборка под конкретную архитектуру:

```bash
docker buildx build --platform linux/amd64 -t avito-hunter:amd64 .
docker buildx build --platform linux/arm64 -t avito-hunter:arm64 .
```

Multi-platform сборка (нужен Buildx; для чужой архитектуры — QEMU):

```bash
docker buildx create --name avito-builder --use
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  -t <registry>/avito-hunter:latest \
  --push .
```

На x86_64-хосте QEMU для arm64 включает Docker Desktop или:

```bash
docker run --privileged --rm tonistiigi/binfmt --install arm64
```

Сборка под эмуляцией подтверждает только то, что образ собирается. Работа
Chromium/Playwright проверена на физическом ARM64 (Banana Pi R4, OpenWrt) и
AMD64 (Kali Linux).

### OpenWrt

На OpenWrt (проверено на Banana Pi R4) штатная конфигурация Docker не
пропускает новые подключения к опубликованным портам. Перед первым запуском
добавьте правило conntrack и перезапустите dockerd:

```sh
uci set dockerd.firewall.extra_iptables_args='-m conntrack --ctstate NEW'
uci commit dockerd
/etc/init.d/dockerd restart
```

Это настройка хоста OpenWrt, а не приложения. После неё `docker compose up -d`
и порт `8000` доступны с других устройств в сети.

### Сборка и запуск

```bash
docker compose build
docker compose up -d
```

Приложение откроется на `http://<адрес-хоста>:8000`. На самом хосте это
`http://127.0.0.1:8000`; с других устройств в сети — адрес хоста, например
`http://192.168.1.1:8000` для роутера (Banana Pi R4). Порт можно изменить в
`.env`:

```text
AVITO_PORT=8080
```

Дополнительные аргументы `app.py` передаются через `AVITO_EXTRA_ARGS`
(через пробел), например:

```text
AVITO_EXTRA_ARGS=--no-scheduler
```

### Просмотр логов

```bash
docker compose logs -f
```

Логи приложения также лежат в `/data/logs` внутри volume.

### Остановка

```bash
docker compose down
```

`docker compose down` удаляет контейнер, но **не удаляет** постоянный volume
`avito-hunter-data`. Данные сохраняются. Удалить их можно только явно:

```bash
docker compose down -v
```

### Обновление приложения

```bash
git pull
docker compose build
docker compose up -d
```

### Данные и резервное копирование

Все пользовательские данные находятся в volume `/data`:

```text
/data/
├── avito_hunter.db
├── backups/
├── logs/
├── results/
├── diagnostics/
├── scheduler.stop
└── avito_hunter.lock
```

Настройки, Telegram-токен, прокси и AI-профили хранятся в SQLite внутри
`/data` и переживают пересоздание контейнера.

Резервная копия (контейнер остановлен, чтобы SQLite был в согласованном
состоянии):

```bash
docker compose stop
docker compose run --rm --entrypoint sh avito-hunter \
  -c "tar czf - -C /data ." > avito-hunter-data.tar.gz
docker compose start
```

Восстановление:

```bash
docker compose down
docker compose run --rm --entrypoint sh avito-hunter \
  -c "tar xzf - -C /data" < avito-hunter-data.tar.gz
docker compose up -d
```

Встроенное резервное копирование SQLite доступно и из Web UI: раздел
«Настройки» → «Хранение и обслуживание». Копии складываются в
`/data/backups`.

### Chromium и sandbox

Контейнер работает от непривилегированного пользователя, sandbox Chromium не
отключается. Если в вашем окружении Chromium не запускается из-за ограничений
user namespaces, задайте в `.env`:

```text
AVITO_BROWSER_ARGS=--no-sandbox
```

Это осознанное ослабление защиты; используйте его только если без него
Chromium не стартует.

## Первичная настройка

1. Создайте первый поисковый запрос на странице «Поиски».
2. Установите интервал запуска.
3. При необходимости настройте AI-провайдера в «Настройках».
4. Создайте AI-профиль и задайте критерии анализа.
5. Привяжите профиль к поиску.
6. При необходимости настройте Telegram.
7. Включите автоматический AI-анализ, если он нужен.
8. Наблюдайте за результатами на Dashboard и странице «Объявления».

По умолчанию выключены:

- Telegram-уведомления;
- автоматический AI-анализ;
- AI-фильтрация Telegram;
- экспериментальные настройки браузера.

AI-провайдер не настроен, пока не указаны Base URL и Model. Ручной AI-анализ
доступен и без автоматического режима.

## Интерфейс

- **Главная** — состояние системы и статистика.
- **Поиски** — управление поисковыми запросами.
- **Объявления** — найденные объявления, фильтры и AI-оценки.
- **AI-профили** — критерии анализа и управление профилями.
- **История** — история запусков поиска.
- **Планировщик** — очередь и состояние Scheduler.
- **Настройки** — AI, Telegram, часовой пояс, прокси, хранение,
  обслуживание и резервное копирование.

Карточка объявления открывается из списка и показывает историю цен и
статусов, AI-анализ и связанные поиски. Дата публикации берётся из поисковой
выдачи и помечается `~`, если она приблизительная; страницы объявлений ради
даты не открываются.

Web UI обновляет локальные данные раз в 20 секунд; запросы к Avito из
браузера не выполняются.

## Каталог данных

По умолчанию данные лежат в корне проекта, как раньше. Их можно вынести в один
каталог:

```bash
python app.py --data-dir ./data
```

или через переменную окружения:

```bash
AVITO_DATA_DIR=./data python app.py
```

Структура:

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

Приоритет:

1. явные `--db`, `--log-file`, `--stop-file`, `--collector-log-file`,
   `--results-dir`, `--diagnostics-dir`;
2. `--data-dir`;
3. `AVITO_DATA_DIR`;
4. исторические пути в корне проекта.

Без `--data-dir` поведение не меняется. Автоматического переноса данных нет:
если новый каталог пуст, приложение создаст в нём новую базу, а старую не
тронет.

### Логи

- `scheduler.log` — запуск/остановка планировщика, выбор задания, запуск и
  завершение collector, расписание, итоговая сводка;
- `scheduler_collector.log` — полный вывод collector;
- формат строки: `дата время+смещение уровень [компонент] [run=...]
  [search=...] [source=...] сообщение`;
- `run_id` — короткий идентификатор запуска, общий для планировщика и
  collector; по нему можно проследить весь жизненный цикл задания;
- `AVITO_LOG_LEVEL=DEBUG` включает подробную диагностику этапов;
- в Web UI журнал планировщика показывается в `display_timezone`.

## Данные и резервное копирование

- Основная база — `avito_hunter.db`.
- Логи — `scheduler.log` и `scheduler_collector.log`.
- Результаты и диагностика — `results/`.
- Резервные копии — `backups/`.

При использовании `--data-dir` эти пути находятся внутри него.

База содержит настройки и зашифрованные секреты. Резервные копии следует
хранить в защищённом месте: полная копия SQLite позволяет прочитать пароль
приложения и расшифровать секреты.

### Экспорт и импорт установки

В «Настройках» → «Резервное копирование и перенос» можно создать полный
архив установки и восстановить его на другом устройстве.

**Экспорт**

1. Откройте раздел «Резервное копирование и перенос».
2. Задайте пароль архива и подтвердите его (не короче 8 символов).
3. Нажмите «Экспортировать» — браузер скачает
   `avito-hunter-backup-YYYY-MM-DD_HH-MM-SS.zip`.

Архив содержит:

```text
backup/
├── manifest.json
├── database/avito_hunter.db
├── config/application_config.json
└── security/secrets.enc
```

- `database/avito_hunter.db` — согласованная копия SQLite (SQLite Backup API,
  включая WAL): поиски, объявления, история, AI-анализы и настройки;
- `config/application_config.json` — снимок настроек приложения;
- `security/secrets.enc` — Telegram Bot Token, AI API Key и прокси-учётные
  данные, зашифрованные паролем архива;
- `manifest.json` — формат и версия архива, версия приложения и схемы БД,
  дата, версия SQLite, размеры и SHA-256 файлов.

Секреты шифруются AES-256-GCM; ключ выводится из пароля архива через
PBKDF2-HMAC-SHA256 (300 000 итераций, случайная соль). Пароль архива не
сохраняется в базе, логах и архиве. Без пароля архив создаётся без
`secrets.enc`: секреты в него не попадают, и после импорта их нужно ввести
заново.

**Импорт**

1. Выберите ZIP-архив и введите пароль.
2. Нажмите «Проверить архив» — приложение проверит ZIP, manifest,
   контрольные суммы, целостность SQLite, версии и пароль и покажет
   предварительный просмотр: дату, версию, количество поисков, объявлений и
   AI-анализов, наличие AI/Telegram/прокси и секретов.
3. Нажмите «Восстановить» и подтвердите замену.

Импорт полностью заменяет текущую установку. Перед заменой автоматически
создаётся резервная копия текущей базы в `backups/`; планировщик
останавливается, база заменяется атомарно, выполняются миграции, секреты
перешифровываются новым паролем приложения, затем планировщик запускается
снова. При любой ошибке исходная база восстанавливается из автоматической
копии.

**Переносимость**

Архив не зависит от ОС: внутри только относительные пути. Перенос работает
между Windows, Linux, ARM64 и Docker. В архив не входят и не переносятся:

- браузеры Playwright и системные зависимости;
- Docker-конфигурация, параметры хоста и сетевые настройки;
- абсолютные пути, PID, временные файлы и кэши;
- состояние запущенных задач.

После импорта приложение использует пути и окружение целевой установки.
Архив, созданный более новой версией приложения или с более новой схемой БД,
не принимается; архив со старой схемой проходит штатные миграции.

Журнал операций экспорта и импорта доступен в том же разделе.

Подробности:

- [docs/DATABASE.md](docs/DATABASE.md) — схема и CLI;
- [docs/SECURITY.md](docs/SECURITY.md) — секреты и ограничения защиты;
- [docs/MAINTENANCE.md](docs/MAINTENANCE.md) — резервные копии, очистка,
  ротация.

## Ограничения

- Сбор выполняется по публичной выдаче Avito.
- За один запуск обрабатывается одна страница.
- Пагинация не используется.
- При ограничении доступа Avito (например, HTTP 403/429) сбор
  останавливается или фиксирует диагностическое событие согласно типу
  ответа.
- Приложение не решает CAPTCHA и не использует stealth-плагины. Переключение
  прокси при 403/429/CAPTCHA включается только явно в экспериментальных
  настройках.
- Точность даты публикации зависит от информации, которую отдаёт Avito.
- AI-оценка является результатом модели и требует самостоятельной проверки.

Подробности — в [docs/COLLECTOR.md](docs/COLLECTOR.md) и
[docs/AI.md](docs/AI.md).

## Дополнительная документация

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — архитектура, процессы,
  планировщик, Web API.
- [docs/COLLECTOR.md](docs/COLLECTOR.md) — Playwright, селекторы, даты,
  города, 403/429, диагностика.
- [docs/AI.md](docs/AI.md) — AI-провайдер, профили, промпты, схема
  результата, автоматический анализ.
- [docs/TELEGRAM.md](docs/TELEGRAM.md) — бот, уведомления, outbox, фильтры,
  отложенная отправка.
- [docs/DATABASE.md](docs/DATABASE.md) — таблицы, связи, индексы, миграции,
  CLI.
- [docs/SECURITY.md](docs/SECURITY.md) — пароль приложения, AES-256-GCM,
  PBKDF2, ограничения защиты.
- [docs/MAINTENANCE.md](docs/MAINTENANCE.md) — резервное копирование,
  восстановление, очистка, ротация.
- [docs/DEVELOPMENT_HISTORY.md](docs/DEVELOPMENT_HISTORY.md) — история
  этапов, отчёты и исторические результаты.
- [docs/TESTING.md](docs/TESTING.md) — запуск тестов, структура, фикстуры,
  изоляция.
