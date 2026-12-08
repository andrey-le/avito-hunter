# История разработки Avito Hunter

Назначение: архив этапов, отчётов, исторических проверок и принятых решений.
Это **не пользовательская инструкция**. Актуальное поведение описано в
[README.md](../README.md) и технических документах `docs/`.

Исторические числа, счётчики и результаты тестов относятся к моменту
соответствующего этапа и могут не совпадать с текущей базой.

## Хронология этапов

| Этап | Содержание |
|---|---|
| Initial | первый сборщик одной страницы, SQLite, базовый Web UI |
| Multi-search | несколько поисков, `search_queries`, `listing_searches` |
| Scheduler | очередь, интервалы, `scan_history`, блокировка |
| Telegram | outbox, уведомления, история доставки |
| Maintenance | резервные копии, очистка базы |
| Integrated app | `app.py`, Web UI + Scheduler в одном процессе |
| Stage 8 | статусы объявлений, фильтрация Telegram, часовой пояс |
| Stage 9 | headless по умолчанию, компактная история Telegram |
| AI-1 | AI Provider, OpenAI Compatible API |
| AI-2 | AI-профили |
| AI-3 | ручной AI-анализ и хранение результата |
| AI-4 | автоматический AI-анализ |
| SECRETS-1 | AES-256-GCM, PBKDF2, конверт `AHSE` |
| CP-1 | кроссплатформенность |
| CP-2 | хранение и ротация |
| CP-2.1 | управление хранением из Web UI |
| CP-3 | исправления UI и совместимости |
| CP-3.1 | экспериментальные настройки браузера, отложенный Telegram AI-фильтр |
| NET-1 | список прокси, режимы, переключение, журнал |
| CP-3 | единый каталог данных `--data-dir`/`AVITO_DATA_DIR` |
| UI-1 | дизайн-система и темы |
| UI-2 | каркас приложения и навигация |
| UI-3 | Dashboard |
| UI-4 | страница объявлений |
| UI-5 | поиски, AI-профили, история |
| UI-6 | настройки |
| TG-MULTI-1 | несколько Telegram-профилей, many-to-many привязки |
| TG-MULTI-2 | индивидуальные фильтры привязки «поиск — профиль» |
| TG-MULTI-2.1 | подавление по профилям, поздние AI-события, динамические настройки |
| TG-MULTI-3 | мониторинг профилей, история доставки, безопасный повтор, диагностика |
| BEXT-1/2 | реестр Browser Extensions и раздел в Super-Debug |
| BEXT-3 | интеграционный тест на локальной странице с реальным Playwright |
| BEXT-4 | менеджер расширений: GitHub-каталог, подпись, установка, версии, UI |
| Recent | XHR 429 как предупреждение, полное время обнаружения |

## Ранние этапы

### Initial

- Сбор одной страницы публичной выдачи Avito через Chromium и Playwright.
- Сортировка по дате `s=104`.
- Извлечение ID, заголовка, цены, города, ссылки, описания, даты, резерва и
  доставки.
- Сохранение HTML/PNG/JSON в `results/`.
- Импорт в SQLite: `listings`, `price_history`, `listing_status_history`,
  `scan_history`.

### Multi-search

- Добавлены `search_queries` и `listing_searches`.
- Один поиск — один URL, интервал и расписание.
- Удаление поиска удаляет только связи, но не объявления и историю.
- Прямой URL не создаёт поиск автоматически.

### Scheduler

- Очередь по `COALESCE(next_run_at, created_at)`.
- Последовательный запуск, без параллельных браузеров.
- `last_run_at`, `last_status`, `last_error`, `next_run_at`.
- Файл блокировки `<db>.lock`.
- `scheduler.py --once`, `--status`, `--dry-run`.

### Telegram

- Transactional outbox.
- События `new_listing`, `price_drop`, `reservation`, `search_error`,
  `http_429`.
- Повторные попытки, история доставки.
- Глобальные фильтры резервирования и доставки.

### Maintenance

- Резервные копии через SQLite Backup API.
- Очистка накопленных данных с подтверждением.
- `PRAGMA integrity_check` до и после.

### Integrated app

- `app.py` запускает Web UI и Scheduler в одном процессе.
- `SchedulerManager` владеет потоком, lock и завершением дерева процессов.
- `web_app.py` и `scheduler.py` сохранены для диагностики.
- `init_db()` выполняется один раз в lifespan.

## Stage 8: статусы, фильтры, часовой пояс

- Компактная колонка «Статус» с цветовой точкой.
- `is_reserved`, `shipping_available`, `ready_to_ship`.
- Глобальные фильтры Telegram `telegram_exclude_reserved` и
  `telegram_exclude_delivery`.
- `telegram_suppressed_events`.
- Часовой пояс отображения `display_timezone`.
- Миграция проверена на копии production-базы: `init_db()` дважды подряд не
  изменил счётчики; создана `telegram_suppressed_events`;
  `PRAGMA integrity_check = ok`.
- Резервная копия: `backups/avito_hunter_20261202_192315_stage8_before.db`.

## Stage 9: headless и компактная история Telegram

- Headless по умолчанию; `--show-browser` — только диагностика.
- История Telegram ограничена по высоте 380 px, прокрутка внутри блока.
- Схема SQLite не менялась.
- Резервная копия: `backups/avito_hunter_20261202_200510_stage9_before.db`.

## AI-1: AI Provider

- Один активный OpenAI Compatible провайдер.
- `ai_provider.py`: `chat_completion`, `list_models`, `check_connection`.
- Типизированные ошибки.
- API Key в `ai_secrets` (AES-256-GCM).
- Добавлена только таблица `ai_secrets`.
- Резервная копия: `backups/avito_hunter_20261202_215556_ai1_before.db`.

## AI-2: AI-профили

- Таблица `ai_profiles`.
- `search_queries.ai_profile_id` с `ON DELETE SET NULL`.
- Версия профиля растёт при изменении `prompt`.
- Тест профиля без сохранения результата.
- Резервная копия: `backups/avito_hunter_20261202_224702_ai2_before.db`.

## AI-3: ручной AI-анализ

- Таблица `ai_analyses` (одна запись на объявление).
- Фиксированная схема результата `1.0`.
- Вердикты и score-диапазоны.
- Ручной и повторный анализ.
- Блокировка параллельного анализа.
- Резервная копия: `backups/avito_hunter_20261202_235958_ai3_before.db`.

## AI-4: автоматический AI-анализ

- `ai_auto_analysis.py`, поток `avito-ai-auto`.
- Настройки `ai_auto_*`.
- Анализ только объявлений, впервые найденных после включения.
- Профиль первого поиска по ID.
- Ошибки не останавливают сбор.
- Резервная копия: `backups/avito_hunter_20261203_111510_ai4_before.db`.

## SECRETS-1

- `secret_store.py`.
- PBKDF2-HMAC-SHA256, 200 000 итераций, соль 16 байт.
- AES-256-GCM, nonce 12 байт, тег 16 байт.
- Конверт `AHSE`.
- AAD `avito-hunter:<name>:v1`.
- Пароль приложения в `secret_settings`.
- Резервная копия: `backups/avito_hunter_20261203_114636_secrets1_before.db`.

## CP-1: кроссплатформенность

- Проверка Windows, Linux, macOS.
- `msvcrt.locking` / `fcntl.flock`.
- Завершение дерева процессов.
- UTF-8 stdout.
- `--with-deps` для Linux.
- Резервная копия: `backups/avito_hunter_20261203_125955_cp1_before.db`.

## CP-2: хранение и ротация

- `SafeRotatingFileHandler` для `scheduler.log`.
- Ротация `scheduler_collector.log` перед сбором.
- Очистка `results/` по возрасту и объёму.
- Очистка `backups/` с защитой последних копий.
- Настройки `storage_*`.
- Резервная копия: `backups/avito_hunter_20261203_135744_cp21_before.db`.

## CP-2.1: управление хранением из Web UI

- Раздел «Хранение и ротация» на `/settings`.
- Поля лимитов, карточки состояния, кнопка обслуживания.
- API `/api/settings/storage`, `/api/maintenance/prune`.

## CP-3: исправления UI и совместимости

- Исправления ссылок и вёрстки страницы «Поиски».
- Кроссплатформенные проверки.
- Резервная копия: `backups/avito_hunter_20261203_144247_locations_before.db`.

## CP-3.1: экспериментальный браузер и отложенный AI-фильтр

- `browser_ua_override`, `browser_user_agent`, `browser_visible`,
  `browser_manual_timeout_seconds`.
- Ручная пауза при CAPTCHA в видимом режиме.
- Кнопки «Продолжить»/«Отменить сбор» на странице «Планировщик».
- `telegram_outbox.status = 'held'`.
- `AI_HOLD_SECONDS = 300`.
- AI-балл в сообщении `new_listing`.
- Резервная копия: `backups/avito_hunter_20261203_155231_cp31_before.db`.

## UI-1: дизайн-система

Frontend остаётся без фреймворка: Jinja2-шаблоны, один
`static/css/style.css` и vanilla JS `static/js/app.js`.

- Все цвета, радиусы, тени, отступы, размеры шрифтов и высоты контролов
  вынесены в CSS-переменные `:root`; тёмная тема — `[data-theme="dark"]`.
- Основные токены: `--bg-primary`, `--bg-secondary`, `--surface`,
  `--surface-hover`, `--text-primary`, `--text-secondary`, `--border`,
  `--accent`, `--success`, `--warning`, `--danger`, `--info`, `--radius-md`,
  `--shadow-sm`, `--space-4`, `--control-height-md`, `--text-base`.
- Шрифт: `Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`
  (внешний Inter не загружается).
- Компоненты: `.btn`, `input`/`select`/`textarea`/`checkbox`/`radio`/
  `.switch`, `.panel`/`.stat`, `.badge`, `.listing-status`, `.table-wrap`,
  `.modal`, `.toast`, `.empty-state`, `.spinner`, `.has-tooltip`.
- Иконки — Lucide-подобный набор `ICONS` в `app.js`.
- Переключатель темы `#theme-toggle`; выбор в `localStorage` под ключом
  `avito-theme`; при отсутствии — `prefers-color-scheme`.
- Начальная тема ставится inline-скриптом до загрузки CSS.
- Статика подключается с `?v=<mtime app.js>`.

## UI-2: каркас и навигация

- `templates/base.html`: левая боковая панель, верхняя панель, контент.
- Реальные пункты меню:

| Группа | Пункт | Маршрут | `active_page` |
|---|---|---|---|
| Мониторинг | Главная | `/` | `dashboard` |
| Мониторинг | Поиски | `/searches` | `searches` |
| Мониторинг | Объявления | `/listings` | `listings` |
| Аналитика | AI-профили | `/ai-profiles` | `ai_profiles` |
| Аналитика | История | `/history` | `history` |
| Система | Планировщик | `/scheduler` | `scheduler` |
| Система | Настройки | `/settings` | `settings` |

- Desktop: sidebar 240 px, сворачивается до 68 px, состояние в
  `localStorage` (`avito-sidebar-collapsed`).
- Tablet ≤ 1200 px: sidebar стартует свёрнутым.
- Mobile ≤ 900 px: off-canvas, закрытие по кнопке, затемнению и `Escape`.
- Внизу sidebar — статус планировщика из `/api/scheduler/status`.

## UI-3: Dashboard

- Панель мониторинга на каркасе UI-2 и токенах UI-1.
- Данные из `/api/stats` и `/api/scheduler/status`.
- Блоки: состояние системы, 5 карточек, SVG-график находок 7/30 дней,
  последние события, последние объявления, AI/Telegram, быстрые действия.
- Обновление — существующий 20-секундный таймер.
- График переключается 7/30 дней на клиенте.

## UI-4: страница объявлений

- Компактная таблица с серверной фильтрацией и пагинацией.
- Фильтры: источник, цена, город, резерв, доставка, готовность, AI verdict,
  AI score, наличие анализа, новые 24 ч, изменение цены.
- Сортировка по 5 полям, 25 на страницу.
- Действия: открыть карточку, открыть оригинал.
- На ≤ 900 px таблица превращается в карточки.
- `first_seen_at` отображается как `YYYY-MM-DD HH:MM` в часовом поясе
  приложения (без секунд).
- `published_at` при дневной точности показывается без `00:00:00`; при
  часовой/минутной точности — `YYYY-MM-DD HH:MM`.

## UI-5: поиски, AI-профили, история

- `/searches`: статистика, таблица, действия, модальное окно.
- `/ai-profiles`: панель провайдера, счётчики, карточки профилей.
- `/history`: счётчики, фильтры, таблица, пагинация.

## UI-6: настройки

- `/settings` разбита на секции с навигацией слева.
- Секции: «Общие», «Сбор и планировщик», «AI-провайдер», «AI-анализ»,
  «Telegram», «Хранение и ротация», «Обслуживание базы»,
  «Экспериментальные».
- Секреты показываются только как «Сохранён/Не настроен».

## NET-1: прокси

- Список HTTP/HTTPS/SOCKS5-прокси в одном textarea, с комментариями и
  авторизацией.
- Режимы `direct`, `manual`, `auto`, `auto_wrap`; позиция хранится в
  `app_settings.proxy_position`.
- `proxy_manager.py`: парсер, проверка через нейтральный HTTPS-адрес,
  выбор режима, журнал `proxy_events`.
- `Scheduler` переключает прокси при ошибках транспорта и при
  403/429/CAPTCHA Avito (явный выбор пользователя); не более одной попытки
  на прокси за цикл.
- `public_search_probe.py` получает `--proxy-index` и передаёт прокси в
  `browser.new_context()`.
- Credentials не попадают в `proxy_events`, `scheduler.log`, `scan_history`
  и Telegram.

## CP-3: единый каталог данных

- `app_paths.py` — единый `PathConfig` для БД, backups, logs, results,
  diagnostics, stop и lock.
- `--data-dir` и `AVITO_DATA_DIR`; приоритет: явные path-параметры →
  `--data-dir` → `AVITO_DATA_DIR` → исторические пути.
- `app.py` передаёт конфигурацию в `SchedulerManager`, `web_app.create_app()`
  и `PublicationRunner`.
- Scheduler передаёт сборщику `--results-dir`/`--diagnostics-dir`, пишет
  collector log в настроенный каталог.
- Web UI читает тот же scheduler log, results и diagnostics; maintenance
  использует те же каталоги.
- Без `--data-dir` поведение и расположение данных не изменились.
- Автоматического переноса данных нет.

## Recent

- XHR 429 классифицируется как предупреждение, а не фатальная ошибка.
- `first_seen_at` передаётся с полным временем; в интерфейсе показывается без
  секунд (`YYYY-MM-DD HH:MM`).
- Dashboard показывает успешный сбор с предупреждением жёлтым бейджем.
- Добавлено точное время публикации: CLI `set-published-at`, сохранение
  более точного значения при повторных сканированиях и триггер
  `protect_published_at`.
- Добавлен автоматический сбор точного времени со страницы объявления:
  `--detail-avito-id`, `POST /api/listings/{id}/refresh-publication` и кнопка
  «Обновить время публикации» в карточке.
- AI-валидатор принимает целые `75.0` и `"75"`; `ai_auto_last_error`
  очищается после успешного автоматического анализа.
- Telegram: решения AI-фильтра (`ai_filtered:*`) отделены от ошибок доставки
  (`filtered`/`last_filtered`), счётчик `failed` показывает только реальные
  ошибки.
- Добавлена автоматическая очередь `publication_queue` и `PublicationRunner`;
  JSON-LD `validFrom` используется, если поисковая карточка показывает старую
  дату, а объявление поднято сегодня.
- Dashboard: события сортируются по времени (новые сверху); priority
  используется только как tie-breaker при одинаковом времени.
- Settings: единая ширина карточек (до 960px), вложенные панели заменены
  подсекциями, поля режима/прокси — в двухколоночной сетке.
- NET-2: случайное отклонение интервала опроса в пределах ±N секунд
  (`schedule_jitter_seconds`, 0 — без отклонения).
- Журнал прокси: `created_at` локализуется в `display_timezone`, как остальные
  даты Web UI.
- Проверка SOCKS5: жёсткий таймаут через `asyncio.wait_for`, чтобы молчащий
  прокси не подвешивал проверку.
- Windows: если `%TEMP%` недоступен для записи, сборщик использует `.tmp` для
  артефактов Playwright вместо `EPERM ... mkdtemp`.
- TG-MULTI-1: Telegram переведён на профили (свой бот и Chat ID), появились
  many-to-many привязки поисков и профилей, миграция старой конфигурации в
  профиль «Основной».
- TG-MULTI-2: для каждой пары «поиск — профиль» добавлены фильтры
  `notify_new_listings`, `notify_ai_analyzed`, `notify_ai_passed`,
  `min_ai_score`, `notify_price_drop`, `notify_reserved`, `notify_errors`,
  `notify_429`.
- TG-MULTI-2.1: подавление событий разделено по профилям, поздние
  `ai_score` заново проверяют привязку, held-события используют актуальные
  настройки, `notify_ai_passed` требует активного AI-фильтра с критериями.
- DOCS-1: README и `docs/` приведены к многопрофильной модели Telegram;
  добавлены разделы управления профилями, фильтров, миграции и API.
- TG-MULTI-3: карточки профилей со состоянием и счётчиками, фильтры истории
  доставки, просмотр попыток, безопасный повтор с проверкой профиля и
  постоянных ошибок, диагностика `error_type`/`route`/`elapsed_ms`/`attempt`.
- BEXT-1/2: добавлен типизированный реестр Browser Extensions, единая точка
  подключения после создания Page, изоляция ошибок компонентов и раздел
  `browser_extensions` в Super-Debug; по умолчанию расширения выключены.
- BEXT-3: интеграционный тест с тестовым компонентом на локальной HTML-странице
  проверяет реальные Browser/Context/Page, безопасную операцию, Super-Debug
  JSON и запуск коллектора без расширений.
- BEXT-4: добавлен менеджер расширений с GitHub-каталогом, кэшем, Ed25519,
  SHA-256, безопасной ZIP-распаковкой, установкой/обновлением/откатом,
  SQLite-метаданными, API и разделом «Расширения браузера» в настройках.
  При проверке исправлены: `signature_valid` в каталоге, включение
  расширений из SQLite (а не только из `AVITO_BROWSER_EXTENSIONS`) и откат
  только на более старую версию.
- BEXT-4.1: полная история операций (schema v7), автоматическая проверка
  каталога по интервалу под процессным lock, проверка целостности
  установленных файлов по SHA-256, runtime-проверка совместимости на
  локальной fixture, per-extension блокировки, атомарная установка и
  восстановление прерванных операций после перезапуска.

## Исторические результаты тестов

Ниже — счётчики, зафиксированные в README на момент соответствующих этапов.
Они не являются актуальным прогоном.

- Проверки A–H и миграция: 42/42 passed.
- Проверки I–Q (мультипоиск): 78/78 passed.
- Планировщик A–L: 38/38 passed.
- Web API A–Q: 69/69 passed.
- Интеграционный аудит устойчивости: 34/34 passed.
- Telegram outbox A–T: 35/35 passed.
- Обслуживание базы A–I: 83/83 passed.
- Ссылки на главной A–D: 31/31 passed.
- Dashboard events A–F: 21/21 passed.
- Dashboard events UI A–C: 8/8 passed.
- Страница поисков A–D: 63/63 passed.
- Icon actions A–F: 27/27 passed.
- Планировщик UI A–C: 12/12 passed.
- SchedulerManager A–K: 38/38 passed.
- Integrated lifecycle A–M: 45/45 passed.
- Статусы объявлений A–H: 44/44 passed.
- Фильтрация Telegram A–O: 61/61 passed.
- Часовой пояс A–P: 84/84 passed.
- UI smoke Stage 8 (Playwright, временная БД): 30/30 passed.
- UI-1 темы A–K: 66/66 passed.
- UI-2 каркас A–L: 143/143 passed.
- Dashboard UI-3 A–P: 92/92 passed.
- Объявления UI-4 A–P: 122/122 passed.
- UI-5 страницы A–N: 76/76 passed.
- Настройки UI-6 A–P: 79/79 passed.
- XHR 429 A–J: 42/42 passed.
- Время обнаружения A–H: 29/29 passed.
- UI AI score A–F: 65/65 passed.
- Headless A–L: 39/39 passed.
- Компактная история Telegram A–H: 22/22 passed.
- AI adapter A–T: 45/45 passed.
- AI Web API A–L: 70/70 passed.
- AI UI A–H: 22/22 passed.
- AI profiles A–O: 47/47 passed.
- AI analysis schema A–R: 52/52 passed.
- AI profiles Web API A–N: 72/72 passed.
- AI profiles UI A–H: 14/14 passed.
- AI analyses A–M: 41/41 passed.
- AI analysis service A–N: 27/27 passed.
- AI analyses Web API A–P: 46/46 passed.
- AI analyses UI A–H: 21/21 passed.
- Per-search Telegram A–R: 37/37 passed.
- Per-search Telegram Web API A–H: 38/38 passed.
- Per-search Telegram UI A–D: 15/15 passed.
- Автоматический AI-анализ A–T: 112/112 passed.
- Секреты A–U: 132/132 passed.
- Хранение и ротация A–R: 87/87 passed.
- UI хранения A–J: 104/104 passed.
- Названия городов A–J: 126/126 passed.
- AI-балл в Telegram A–P: 75/75 passed.

## Исторический тестовый запуск (Уфа)

URL:

```text
https://www.avito.ru/ufa/bytovaya_elektronika?context=...&localPriority=0&q=ax+%D1%80%D0%BE%D1%83%D1%82%D0%B5%D1%80+%D0%BD%D0%B0+%D0%B7%D0%B0%D0%BF%D1%87%D0%B0%D1%81%D1%82%D0%B8
```

Фактический результат:

- страниц с карточками: 1;
- причина остановки: `no_next_page`;
- карточек в DOM: 40;
- уникальных объявлений: 40;
- дублей: 0;
- пропущено: 0;
- полных объявлений: 40/40;
- primary-дат (`published_at`): 6/40;
- кандидатов даты (включая JSON-LD): 7/40;
- без любой даты: 33/40;
- `title_count`: 40 из `<title>` (`document_title`);
- `page-title/count` элемент: 1 (не используется как primary);
- DOM: 40, `count_mismatch`: 0;
- зарезервировано: 6/40;
- доставка доступна: 31/40, явно нет: 0/40, неизвестно: 9/40;
- готовность к отправке: 0/40 true, 40/40 unknown;
- география: Уфа, район, радиус, `scope=regional`, `location_id=646600`,
  `federal=false`;
- сортировка `s=104` подтверждена;
- HTTP документа: 200 (в этом прогоне без промежуточного 439);
- XHR 429: не обнаружен в этом прогоне;
- проверка порядка дат: `partially_verified`, сравнимых пар 5, нарушений 0.

Примеры primary-дат:

| ID | `published_at_text` | `published_at` | Источник |
|---|---|---|---|
| `8554036500` | `3 дня назад` | `2026-11-29T00:00:00+05:00` | `item-date` |
| `8579193312` | `3 дня назад` | `2026-11-29T00:00:00+05:00` | `item-date` |
| `8653639990` | `3 дня назад` | `2026-11-29T00:00:00+05:00` | `item-date` |
| `8462744927` | `7 дней назад` | `2026-11-25T00:00:00+05:00` | `item-date` |

Дополнительный кандидат: `8338408929` — JSON-LD `validFrom=2026-11-09`,
confidence `low`. Он сохранён в `date_candidates`, но не используется как
primary `published_at`, потому что конфликтует с порядком сортировки.

## Исторические production-счётчики

После первых двух поисков:

- `search_queries`: 2;
- `listing_searches`: 60;
- `listings`: 50;
- объявлений в двух поисках: 10;
- объявлений без связи: 0;
- поиск 1: 40 объявлений;
- поиск 2: 20 объявлений.

Отчёт production-базы:

- 50 listings;
- 9 зарезервированных;
- 41 актуальных (включая неизвестные);
- 1 явно незарезервированное;
- 40 с неизвестным резервированием;
- 37 с доставкой;
- 0 готовых к отправке;
- 2 поиска;
- 60 связей;
- 10 объявлений в двух поисках;
- 0 без связи;
- `telegram_outbox=0`;
- `telegram_delivery_history=0`.

Текущая production-база выросла после последующих запусков планировщика; её
фактические счётчики смотрите через
`python avito_db.py --db avito_hunter.db report`.

## Исторические аудиты

### 43/39

- `[data-marker="page-title/count"]` = 43;
- `[data-marker="item"]` = 39;
- видимых карточек = 39;
- скрытых карточек = 0;
- следующей страницы нет;
- после прокрутки количество не изменилось.

Это не ленивая загрузка и не скрытые карточки. Серверный счётчик и фактически
отрисованный DOM могут расходиться. Модуль не добавляет недостающие карточки.

### 40/40 и `page-title/count=1`

- `<title>` = 40 объявлений;
- `[data-marker="page-title/count"]` = 1;
- `[data-marker="item"]` = 40.

Старая логика брала `page-title/count` как primary и получала 1. Теперь
primary `title_count` берётся из `<title>` (40), а `page-title/count`
сохраняется отдельно как `title_count_element_value=1`. Поэтому
`count_mismatch=0`, а не `-39`.

### HTTP 439 при `blocked: false`

На странице 1 в одном запуске было два ответа основного документа:
`439 → 200`. `page.goto()` возвращал первый ответ (439), но затем документ
отдавал 200, и карточки успешно рендерились. Поэтому 439 — промежуточный
ответ, а не финальная блокировка. Решение о блокировке принимается по
финальному статусу и фактическому содержимому.

### HTTP 429

В федеральном прогоне документ отдал 200, но XHR `/web/2/ft` вернул 429.
Модуль сохранил `status`, `url`, `resource_type` и `received_at` в
`api_responses`, записал `http_429_observed=true` и `audit.http_429`, не
выполнял повторных запросов и сохранил уже отрисованные 40 карточек.

Если 429 приходит на основной документ, сбор останавливается. Если 429
приходит на XHR, но документ 200 и карточки есть, данные сохраняются, а
ограничение фиксируется отдельно.

### Дубли между страницами

На широкой выдаче страница 3 может начинаться с карточек, которые уже были в
конце страницы 2: лента, отсортированная по дате, сдвигается между запросами.
В проверенном запуске было 3 таких ID. Модуль удаляет дубли по
`data-item-id`, сохраняя `duplicates` и `duplicate_ids` в статистике.

### Теряются ли карточки при загрузке/прокрутке

Модуль ждёт появления `[data-marker="item"]`, затем дополнительное время. В
проверенной выдаче прокрутка не добавляла карточек, скрытых карточек не было.
Для диагностики сохраняются `visible_cards` и `hidden_cards`; если карточки
не появились, страница сохраняется, а в `errors` пишется причина.

## Исторические решения

- Одна страница за запуск вместо пагинации — из-за 429 и отказа от обхода
  ограничений.
- `title_count` из `<title>`, а не из `page-title/count` — из-за
  несогласованного элемента.
- 439 не считается блокировкой — из-за промежуточного ответа `439 → 200`.
- XHR 429 — предупреждение, а не ошибка — чтобы не терять успешный сбор.
- AI-анализ вынесен из сборщика в отдельный поток — чтобы медленный провайдер
  не блокировал сбор.
- Автоматический анализ не переанализирует накопленную базу — окно
  `ai_auto_enabled_at`.
- Telegram outbox создаётся в транзакции импорта — чтобы не терять события.
- Отложенная отправка `held` — чтобы AI-фильтр мог отфильтровать объявление
  до отправки, но уведомление не терялось при недоступном AI.
- Секреты шифруются, но пароль лежит в той же базе — это осознанное
  ограничение модели защиты.

## Резервные копии этапов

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
- `avito_hunter_20261203_005555_telegram4_before.db` — перед этапом
  индивидуальных Telegram-настроек;
- `avito_hunter_20261203_111510_ai4_before.db` — перед этапом
  автоматического AI-анализа;
- `avito_hunter_20261203_114636_secrets1_before.db` — перед этапом секретов;
- `avito_hunter_20261203_125955_cp1_before.db` — перед CP-1;
- `avito_hunter_20261203_135744_cp21_before.db` — перед CP-2.1;
- `avito_hunter_20261203_144247_locations_before.db` — перед этапом городов;
- `avito_hunter_20261203_155231_cp31_before.db` — перед CP-3.1;
- `avito_hunter_20261203_181939_stale_scans_before.db` — перед этапом
  восстановления зависших сканов.

## Связанные документы

- [README.md](../README.md) — актуальная точка входа.
- [ARCHITECTURE.md](ARCHITECTURE.md) — текущая архитектура.
- [COLLECTOR.md](COLLECTOR.md) — текущий сборщик.
- [AI.md](AI.md) — текущий AI.
- [TELEGRAM.md](TELEGRAM.md) — текущий Telegram.
- [EXTENSIONS.md](EXTENSIONS.md) — текущие Browser Extensions.
- [DATABASE.md](DATABASE.md) — текущая схема.
- [SECURITY.md](SECURITY.md) — текущая модель секретов.
- [MAINTENANCE.md](MAINTENANCE.md) — текущее обслуживание.
- [TESTING.md](TESTING.md) — актуальные тесты.
