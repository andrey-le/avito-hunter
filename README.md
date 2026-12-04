# Avito Hunter

Avito Hunter — локальная система мониторинга объявлений Avito. Позволяет
создавать поисковые запросы, автоматически отслеживать новые объявления и
изменения предложений, анализировать объявления с помощью AI и получать
уведомления в Telegram.

- Python-приложение с локальным Web UI.
- SQLite для хранения данных.
- Chromium + Playwright для сбора публичной выдачи.
- Работает на Windows, Linux и macOS.
- Docker не обязателен.
- Основной способ запуска — `python app.py`.

## Возможности

### Мониторинг объявлений

- несколько независимых поисков;
- индивидуальный интервал каждого поиска;
- автоматический планировщик;
- ручной запуск поиска;
- сбор новых объявлений;
- история изменения цен;
- отслеживание резервирования и доставки;
- определение города;
- список объявлений с фильтрами, сортировкой и пагинацией;
- карточка объявления с историей.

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
- AI-оценка в уведомлении, если анализ уже доступен.

### Управление и обслуживание

- Web Dashboard;
- история запусков;
- состояние планировщика;
- светлая и тёмная темы;
- настройка часового пояса;
- шифрование секретов;
- резервное копирование SQLite;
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

Репозиторий проекта:

```text
https://github.com/andrey-le/avito-hunter.git
```

### Windows PowerShell

```powershell
git clone https://github.com/andrey-le/avito-hunter.git
cd avito-hunter

py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m playwright install chromium
```

### Linux

```bash
git clone https://github.com/andrey-le/avito-hunter.git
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
git clone https://github.com/andrey-le/avito-hunter.git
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

## Первый запуск

```bash
python app.py
```

После запуска откройте:

```text
http://127.0.0.1:8000
```

`python app.py` запускает Web UI и Scheduler одновременно. Сервер слушает
только `127.0.0.1`.

Дополнительные команды:

```bash
python app.py --help
```

Только Web UI, без планировщика:

```bash
python app.py --no-scheduler
```

Диагностический режим с видимым окном Chromium:

```bash
python app.py --show-browser
```

Остановка — `Ctrl+C`. В стандартном режиме браузер работает headless, окно
Chromium не появляется.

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
- **Настройки** — AI, Telegram, часовой пояс, хранение и обслуживание.

Карточка объявления открывается из списка и показывает историю цен и
статусов, AI-анализ и связанные поиски.

Web UI обновляет локальные данные раз в 20 секунд; запросы к Avito из
браузера не выполняются.

## Данные и резервное копирование

- Основная база — `avito_hunter.db`.
- Логи — `scheduler.log` и `scheduler_collector.log`.
- Результаты и диагностика — `results/`.
- Резервные копии — `backups/`.

База содержит настройки и зашифрованные секреты. Резервные копии следует
хранить в защищённом месте: полная копия SQLite позволяет прочитать пароль
приложения и расшифровать секреты.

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
- Приложение не использует CAPTCHA-solving, stealth-плагины и обход
  авторизации.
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
