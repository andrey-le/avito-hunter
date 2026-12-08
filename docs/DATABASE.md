# База данных SQLite

Назначение: описать схему SQLite, назначение таблиц, связи, индексы,
миграции, CLI и импорт объявлений. Пользовательская инструкция — в
[README.md](../README.md).

## Общие сведения

- Основная база — `avito_hunter.db` в каталоге проекта.
- `--data-dir`/`AVITO_DATA_DIR` помещает базу в `<data-dir>/avito_hunter.db`;
  явный `--db` имеет приоритет.
- Путь можно изменить через `--db` у `app.py`, `scheduler.py`, `web_app.py`
  и `avito_db.py`, а также через `--db-path` у сборщика.
- SQLite встроен в Python; отдельный сервер не требуется.
- Соединение (`avito_db.connect`) включает:
  - `row_factory = sqlite3.Row`;
  - `PRAGMA foreign_keys = ON`;
  - `PRAGMA busy_timeout = 30000`;
  - `PRAGMA journal_mode = WAL`.
- WAL позволяет Web UI читать базу, пока сборщик пишет.
- `avito_db.DEFAULT_DB_PATH` — `<каталог проекта>/avito_hunter.db`. Запуск из
  другого каталога не создаёт новую базу. Явно переданный относительный путь
  (`--db data.db`) разрешается относительно текущего рабочего каталога.

### Время в базе

- Внутренние метки времени (`first_seen_at`, `last_seen_at`, время сканов,
  `next_run_at`, outbox, `analyzed_at`) хранятся в UTC со смещением `+00:00`.
- `published_at` — исключение: это настенное время Avito, интерпретированное
  в `display_timezone` в момент сбора. Оно хранится с явным смещением, но не
  является внутренним моментом времени: при смене `display_timezone` дата и
  время не пересчитываются, меняется только смещение при отображении.
- Сортировка `published_desc` сравнивает настенную часть
  (`substr(published_at, 1, 19)`), поэтому смешанные смещения не ломают
  порядок.
- CP-4 не меняет формат хранения и не выполняет миграцию существующих
  записей.

## Таблицы

### `listings`

Текущее состояние объявления.

| Колонка | Назначение |
|---|---|
| `avito_id` | PK, ID объявления Avito |
| `title` | заголовок |
| `price` | цена |
| `url` | ссылка |
| `location` | город |
| `published_at` | дата публикации (ISO, настенное время Avito в `display_timezone` на момент сбора) |
| `published_at_text` | исходный текст даты |
| `published_at_precision` | точность даты |
| `published_at_source` | источник primary-даты |
| `published_at_confidence` | уверенность |
| `first_seen_at` | первое обнаружение |
| `last_seen_at` | последнее обнаружение |
| `last_price_change_at` | последнее изменение цены |
| `status` | статус объявления (`active` по умолчанию) |
| `is_reserved` | резервирование (`true`/`false`/`NULL`) |
| `reserved_at` | первое обнаружение резервирования |
| `reserved_text` | исходная надпись о резервировании |
| `shipping_available` | доставка (`true`/`false`/`NULL`) |
| `ready_to_ship` | готовность к отправке (`true`/`false`/`NULL`) |
| `shipping_text` | исходная надпись о доставке |
| `availability_checked_at` | время проверки доступности |
| `raw_json` | исходная запись сборщика |

### `price_history`

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `avito_id` | ID объявления |
| `price` | цена |
| `observed_at` | время наблюдения |

Начальная цена пишется при первом обнаружении; новая запись — только при
фактическом изменении.

### `listing_status_history`

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `avito_id` | ID объявления |
| `status_type` | `reservation`, `shipping_available`, `ready_to_ship` |
| `old_value` | прежнее значение |
| `new_value` | новое значение |
| `observed_at` | время наблюдения |
| `source_text` | исходный текст |

Начальные статусы новых объявлений пишутся с `old_value = NULL`;
`scan_history.status_changes` считает только переходы уже существующих
объявлений.

### `scan_history`

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `started_at` | начало |
| `finished_at` | завершение |
| `status` | `running`, `success`, `failed`, `error` |
| `cards_found` | карточек найдено |
| `new_listings` | новых объявлений |
| `updated_listings` | обновлено |
| `price_changes` | изменений цены |
| `status_changes` | изменений статусов |
| `duplicates` | дублей |
| `errors` | текст ошибок/предупреждений |
| `search_id` | FK на `search_queries` (может быть `NULL`) |

### `search_queries`

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `name` | название |
| `url` | URL выдачи |
| `enabled` | поиск включён |
| `interval_minutes` | интервал запуска |
| `created_at`, `updated_at` | даты |
| `last_run_at` | последний запуск |
| `next_run_at` | следующий запуск |
| `last_status` | `success`/`error` |
| `last_error` | текст ошибки |
| `ai_profile_id` | FK на `ai_profiles`, `ON DELETE SET NULL` |
| `telegram_enabled` | рассылка для поиска |
| `ai_filter_enabled` | AI-фильтр |
| `ai_min_score` | минимальный score |
| `ai_allowed_verdicts` | разрешённые вердикты |
| `ai_unanalyzed_policy` | `send`/`skip` |

### `ai_profiles`

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `name` | название |
| `description` | описание |
| `prompt` | критерии анализа |
| `enabled` | профиль включён |
| `version` | версия (растёт при изменении `prompt`) |
| `created_at`, `updated_at` | даты |

### `ai_analyses`

Одна актуальная AI-запись на объявление.

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `listing_id` | UNIQUE, FK на `listings`, `ON DELETE CASCADE` |
| `profile_id` | FK на `ai_profiles`, `ON DELETE SET NULL` |
| `profile_version` | версия профиля на момент анализа |
| `model` | модель |
| `schema_version` | версия схемы результата |
| `score` | 0–100 |
| `verdict` | вердикт |
| `confidence` | уверенность |
| `result_json` | валидированный результат |
| `analyzed_at` | время анализа |

### `listing_searches`

Связь объявления и поиска.

| Колонка | Назначение |
|---|---|
| `avito_id` | FK на `listings`, `ON DELETE CASCADE` |
| `search_id` | FK на `search_queries`, `ON DELETE CASCADE` |
| `first_found_at` | первое нахождение |
| `last_found_at` | последнее нахождение |

PK — `(avito_id, search_id)`.

### `scheduler_state`

Key/value-таблица состояния планировщика.

| Колонка | Назначение |
|---|---|
| `key` | PK |
| `value` | значение |
| `updated_at` | время обновления |

Фактические ключи: `last_check_at`, `current_search_id`, `last_finished_at`,
`last_error`, `started_at`, `stopped_at`.

### `app_settings`

Key/value-таблица обычных настроек.

| Колонка | Назначение |
|---|---|
| `key` | PK |
| `value` | значение |
| `updated_at` | время обновления |

Основные группы ключей:

- Telegram: `telegram_bot_name`, `telegram_chat_id`, `telegram_enabled`,
  `telegram_notify_*`, `telegram_exclude_reserved`,
  `telegram_exclude_delivery`, `telegram_proxy_*`, `telegram_last_check_*`,
  `telegram_profiles_migration_note`; профили и привязки хранятся в
  отдельных таблицах `telegram_profiles` и `search_telegram_profiles`;
- часовой пояс: `display_timezone`;
- AI-провайдер: `ai_provider_name`, `ai_base_url`, `ai_model`,
  `ai_temperature`, `ai_max_tokens`, `ai_timeout_seconds`;
- автоматический AI-анализ: `ai_auto_enabled`, `ai_auto_max_per_cycle`,
  `ai_auto_timeout_seconds`, `ai_auto_enabled_at`,
  `ai_auto_analyzed_total`, `ai_auto_errors_total`, `ai_auto_last_error`,
  `ai_auto_last_run_at`;
- хранение: `storage_results_retention_days`, `storage_results_max_bytes`,
  `storage_backups_retention_days`, `storage_backups_keep_last`,
  `storage_log_max_bytes`, `storage_log_backup_count`,
  `storage_last_maintenance_at`;
- экспериментальный браузер: `browser_ua_override`, `browser_user_agent`,
  `browser_visible`, `browser_manual_timeout_seconds`,
  `browser_manual_state`, `browser_manual_reason`,
  `browser_manual_started_at`, `browser_manual_scan_id`;
- прокси (NET-1): `proxy_list_text`, `proxy_mode`, `proxy_selected`,
  `proxy_position`, `proxy_check_timeout_seconds`;
- интервал опроса (NET-2): `schedule_jitter_seconds` (0–3600, 0 — без
  отклонения).

### `secret_settings`

Одна строка (`id = 1`):

| Колонка | Назначение |
|---|---|
| `app_password` | пароль приложения (генерируется случайно) |
| `kdf_salt` | соль PBKDF2 |
| `kdf_iterations` | число итераций |
| `format_version` | версия формата |
| `created_at`, `updated_at` | даты |

Пароль никогда не выводится в API, HTML и логи.

### `telegram_secrets`

| Колонка | Назначение |
|---|---|
| `key` | PK, логическое имя секрета |
| `value` | конверт AES-256-GCM (`BLOB`) |
| `updated_at` | время обновления |

### `ai_secrets`

Та же структура, что `telegram_secrets`; хранит API Key AI-провайдера.

### `telegram_profiles`

Профили Telegram (TG-MULTI-1): отдельный бот и получатель.

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `name` | пользовательское название |
| `chat_id` | получатель |
| `enabled` | профиль активен |
| `created_at` | создание |
| `updated_at` | изменение |

Токен профиля хранится не здесь, а в `telegram_secrets` под ключом
`profile_<id>_token` (AES-256-GCM).

### `search_telegram_profiles`

Связь many-to-many между поисками и профилями. С TG-MULTI-2 здесь же
хранятся индивидуальные фильтры уведомлений для пары «поиск — профиль».

| Колонка | Назначение |
|---|---|
| `search_id` | FK на `search_queries(id)`, ON DELETE CASCADE |
| `profile_id` | FK на `telegram_profiles(id)`, ON DELETE CASCADE |
| `created_at` | создание связи |
| `notify_new_listings` | присылать новые объявления (по умолчанию `1`) |
| `notify_ai_analyzed` | только после появления AI-анализа (`0`) |
| `notify_ai_passed` | только прошедшие активный AI-фильтр поиска с критериями (`0`) |
| `min_ai_score` | минимальный AI score, `NULL` — без ограничения |
| `notify_price_drop` | присылать снижение цены (`1`) |
| `notify_reserved` | присылать резервирование (`1`) |
| `notify_errors` | присылать ошибки поиска (`1`) |
| `notify_429` | присылать HTTP 429 (`1`) |

PK — `(search_id, profile_id)`; индекс по `profile_id`. Значения по
умолчанию сохраняют поведение TG-MULTI-1: все типы событий включены,
AI-фильтры выключены.

### `telegram_outbox`

Transactional outbox уведомлений.

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `event_type` | тип события |
| `event_key` | ключ дедупликации (не уникален сам по себе) |
| `payload_json` | данные сообщения |
| `status` | `pending`, `held`, `sending`, `sent`, `failed` |
| `attempts` | число попыток |
| `created_at` | создание |
| `next_attempt_at` | следующая попытка |
| `sent_at` | отправлено |
| `last_error` | последняя ошибка |
| `telegram_message_id` | ID сообщения Telegram |
| `profile_id` | получатель; уникальность пары `(event_key, profile_id)` |

### `telegram_delivery_history`

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `outbox_id` | FK на `telegram_outbox` |
| `profile_id` | профиль-получатель |
| `attempted_at` | время попытки |
| `status` | `sent`, `failed`, `retry` |
| `http_status` | HTTP-статус |
| `error` | ошибка |
| `response_json` | ответ Telegram |
| `error_type` | категория ошибки (`network`, `proxy_unavailable`, `token`, `api`, `rate_limit`, `timeout`, `tls`, `config`) |
| `route` | `direct` или `scheme://host:port` |
| `elapsed_ms` | длительность попытки |
| `attempt` | номер попытки |

### `telegram_suppressed_events`

Терминальные маркеры подавления. С TG-MULTI-2.1 событие подавляется
отдельно для каждой пары «событие — профиль».

| Колонка | Назначение |
|---|---|
| `event_key` | ключ события, часть составного PK |
| `profile_id` | получатель, часть составного PK; `0` — legacy-запись |
| `event_type` | тип события |
| `avito_id` | ID объявления |
| `reason` | причина подавления |
| `created_at` | время |

PK — `(event_key, profile_id)`. Записи с `profile_id = 0` — старые
«глобальные» маркеры; они учитываются только legacy-фолбэком на первый
профиль и не блокируют явные привязки.

Запись создаётся в той же транзакции, что и импорт объявления; событие не
попадает в `telegram_outbox` и не отправляется.

### `publication_queue`

Устаревшая очередь точного времени публикации со страницы объявления.
Таблица сохранена для совместимости со старыми базами; начиная с отказа от
открытия карточек объявлений новые записи в неё не добавляются.

| Колонка | Назначение |
|---|---|
| `avito_id` | PK, ID объявления |
| `status` | `pending`, `blocked`, `done`, `failed` |
| `attempts` | число попыток |
| `next_attempt_at` | время следующей попытки |
| `last_error` | последняя ошибка |
| `created_at`, `updated_at` | даты |

Существующие строки не удаляются и не пересчитываются.

### `proxy_events`

Журнал использования прокси (NET-1).

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `created_at` | время события |
| `search_id` | ID поиска |
| `search_name` | название поиска на момент события |
| `proxy` | `scheme://host:port` без логина и пароля |
| `result` | `success` или `error` |
| `error` | причина ошибки без credentials |
| `switched` | был ли переход к следующему прокси |
| `next_proxy` | следующий прокси без credentials |
| `final_result` | `success`, `switched` или `error` |

Пароли и логины в журнал не попадают: `proxy_manager.record_proxy_event()`
вызывает `sanitize_proxy_text()`.

### `backup_events`

Журнал операций экспорта и импорта установки (BK-1).

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `created_at` | время операции |
| `operation` | `export` или `import` |
| `result` | `success` или `error` |
| `archive_size` | размер ZIP-архива в байтах |
| `app_version` | версия приложения |
| `error` | причина ошибки без секретов |

Пароли архивов, токены и содержимое секретов в журнал не записываются.

### `browser_extension_settings`

Key/value настройки менеджера расширений (например, лимит версий).

| Колонка | Назначение |
|---|---|
| `key` | PK |
| `value` | значение |
| `updated_at` | время обновления |

### `browser_extension_repository_settings`

Настройки каталога GitHub.

| Колонка | Назначение |
|---|---|
| `id` | PK, всегда `1` |
| `catalog_url` | HTTPS URL `catalog.json` |
| `repository` | `owner/name` |
| `check_interval_minutes` | интервал проверки обновлений |
| `last_sync_at` | последняя успешная синхронизация |
| `last_sync_error` | последняя ошибка без секретов |
| `updated_at` | время изменения |

### `browser_extension_installations`

Установленные версии расширений.

| Колонка | Назначение |
|---|---|
| `extension_id` | ID расширения, часть PK |
| `version` | версия, часть PK |
| `active` | активная версия расширения |
| `enabled` | включено пользователем |
| `installed_at` | время установки |
| `source` | repository/источник |
| `signature_status` | результат проверки подписи |
| `sha256` | SHA-256 ZIP |
| `manifest_json` | проверенный манифест |
| `path` | каталог установленной версии |
| `last_error` | последняя ошибка загрузки |
| `last_run_at` | последний запуск коллектора |
| `last_run_status` | статус последнего запуска |
| `last_run_error` | ошибка последнего запуска |

Уникальный частичный индекс гарантирует одну активную версию на расширение.

### `browser_extension_operations`

История операций менеджера: install, update, rollback, delete.

| Колонка | Назначение |
|---|---|
| `id` | PK |
| `extension_id` | ID расширения |
| `operation` | тип операции |
| `status` | `running`, `completed`, `failed` |
| `created_at` | начало |
| `finished_at` | завершение |
| `error` | безопасный текст ошибки |
| `details_json` | результат операции |

## Связи

```text
search_queries 1 ─── N listing_searches N ─── 1 listings
search_queries 1 ─── N scan_history
ai_profiles    1 ─── N search_queries        (ON DELETE SET NULL)
ai_profiles    1 ─── N ai_analyses           (ON DELETE SET NULL)
listings       1 ─── 1 ai_analyses           (ON DELETE CASCADE)
listings       1 ─── N price_history
listings       1 ─── N listing_status_history
telegram_outbox 1 ── N telegram_delivery_history
```

`price_history` и `listing_status_history` не имеют FK на `listings`: история
сохраняется независимо от текущей записи.

## Индексы

| Индекс | Колонки |
|---|---|
| `idx_listings_status` | `listings(status)` |
| `idx_listings_reserved` | `listings(is_reserved)` |
| `idx_listings_last_seen` | `listings(last_seen_at)` |
| `idx_listings_first_seen` | `listings(first_seen_at)` |
| `idx_price_history_avito` | `price_history(avito_id, observed_at)` |
| `idx_status_history_avito` | `listing_status_history(avito_id, status_type, observed_at)` |
| `idx_scan_history_started` | `scan_history(started_at)` |
| `idx_scan_history_search` | `scan_history(search_id)` |
| `idx_search_queries_enabled` | `search_queries(enabled)` |
| `idx_listing_searches_search` | `listing_searches(search_id)` |
| `idx_listing_searches_avito` | `listing_searches(avito_id)` |
| `idx_telegram_outbox_status` | `telegram_outbox(status, next_attempt_at)` |
| `idx_telegram_outbox_event_profile` | UNIQUE `telegram_outbox(event_key, profile_id)` |
| `idx_telegram_history_outbox` | `telegram_delivery_history(outbox_id, attempted_at)` |
| `idx_search_telegram_profiles_profile` | `search_telegram_profiles(profile_id)` |
| `idx_ai_analyses_verdict` | `ai_analyses(verdict)` |
| `idx_ai_analyses_score` | `ai_analyses(score)` |
| `idx_ai_analyses_analyzed_at` | `ai_analyses(analyzed_at)` |

## Миграции

`avito_db.init_db()`:

- создаёт отсутствующие таблицы и индексы;
- добавляет недостающие столбцы в `listings`, `scan_history` и
  `search_queries`;
- создаёт `search_queries`, `ai_profiles`, `ai_analyses`, `listing_searches`,
  `scheduler_state`, `app_settings`, `telegram_secrets`, `ai_secrets`,
  `telegram_outbox`, `telegram_delivery_history`,
  `telegram_suppressed_events`, `telegram_profiles`,
  `search_telegram_profiles`;
- безопасно вызывается повторно.

Версия схемы хранится в `PRAGMA user_version` (`DB_SCHEMA_VERSION = 6`).
Миграция TG-MULTI-1 при `user_version < 2`:

1. проверяет `PRAGMA integrity_check`;
2. создаёт резервную копию в `backups/` через `maintenance.create_backup`;
3. в одной транзакции создаёт профиль «Основной» из глобальных
   `bot_token`/`chat_id`, привязывает поиски с `telegram_enabled = 1`,
   перестраивает `telegram_outbox` (снимает `UNIQUE(event_key)`, добавляет
   `profile_id` и уникальный индекс `(event_key, profile_id)`), проставляет
   `profile_id` существующим строкам;
4. выставляет `user_version = 2`.

Миграция TG-MULTI-2 при `user_version < 3`:

1. идемпотентно добавляет в `search_telegram_profiles` колонки
   `notify_new_listings`, `notify_ai_analyzed`, `notify_ai_passed`,
   `min_ai_score`, `notify_price_drop`, `notify_reserved`, `notify_errors`,
   `notify_429` с значениями по умолчанию;
2. выставляет `user_version = 3`.

Миграция TG-MULTI-2.1 при `user_version < 4`:

1. перестраивает `telegram_suppressed_events` с составным PK
   `(event_key, profile_id)`;
2. для каждой старой записи находит все строки `telegram_outbox` с этим
   `event_key` и создаёт маркер для каждого профиля; если строк нет и в базе
   ровно один профиль — привязывает к нему, иначе оставляет
   `profile_id = 0`;
3. выставляет `user_version = 4`.

Миграция TG-MULTI-3 при `user_version < 5`:

1. идемпотентно добавляет в `telegram_delivery_history` колонки
   `error_type`, `route`, `elapsed_ms`, `attempt`;
2. существующие записи истории сохраняются, новые поля остаются `NULL`;
3. выставляет `user_version = 5`.

Миграция BEXT-4 при `user_version < 6`:

1. создаёт `browser_extension_settings`,
   `browser_extension_repository_settings`,
   `browser_extension_installations`, `browser_extension_operations`;
2. создаёт уникальный частичный индекс активной версии;
3. выставляет `user_version = 6`.

Миграция BEXT-4.1 при `user_version < 7`:

1. добавляет в `browser_extension_operations` колонки `source_version`,
   `target_version`, `source`, `duration_ms`;
2. добавляет в `browser_extension_installations` колонку `files_json`
   (SHA-256 установленных файлов);
3. выставляет `user_version = 7`.

Существующие данные не изменяются. Перед миграцией создаётся резервная
копия; при ошибке транзакция откатывается, `user_version` не меняется.

Старые записи не удаляются и не трактуются как подавление для всех профилей.
Перед миграцией создаётся резервная копия; при ошибке транзакция
откатывается, `user_version` не меняется.

Существующие привязки сохраняются и получают поведение TG-MULTI-1. Перед
любой миграцией создаётся резервная копия; при ошибке транзакция
откатывается, `user_version` не меняется.

При ошибке транзакция откатывается, `user_version` не меняется, резервная
копия остаётся. Если глобальные токен или Chat ID отсутствуют, профиль не
создаётся, причина пишется в `app_settings.telegram_profiles_migration_note`.
База с `user_version` больше поддерживаемой не изменяется: приложение
сообщает об ошибке и завершает работу.

Существующие записи, история цен и статусов не удаляются. Старые объявления
после миграции остаются без связей с поисками; фиктивные поиски не создаются.
Новые настройки не создаются принудительно: при отсутствии они читаются как
значения по умолчанию, поэтому миграция не меняет поведение существующей
базы.

`search_queries.ai_profile_id` и настройки Telegram-рассылки добавляются
идемпотентно; существующие поиски получают `telegram_enabled=1`,
`ai_filter_enabled=0`, `ai_min_score=NULL`, `ai_allowed_verdicts=NULL`,
`ai_unanalyzed_policy='send'`.

`avito_db.recover_stale_scans()` при старте приложения закрывает зависшие
записи `scan_history` со статусом `running`.

## CLI базы

```powershell
python avito_db.py --db avito_hunter.db init
python avito_db.py --db avito_hunter.db import --json tests\fixtures\listings_40.json
python avito_db.py --db avito_hunter.db import --json tests\fixtures\search2_20.json --search-id 2
python avito_db.py --db avito_hunter.db report
```

Точное время публикации можно задать вручную, если оно известно со страницы
объявления:

```powershell
python avito_db.py --db avito_hunter.db set-published-at `
  --avito-id 8504730810 `
  --value "2026-12-03T15:40:00+05:00" `
  --text "вчера в 15:40"
```

Команда выставляет `published_at_precision='minute'`,
`published_at_source='item-detail'` и `published_at_confidence='high'`.
Последующие сканирования, которые видят только относительную дату («вчера»),
не затирают более точное значение: `prefer_published_at()` и триггер
`protect_published_at` сохраняют его.

Автоматического получения точного времени со страницы объявления больше нет:
сборщик не открывает карточки ради даты. `set-published-at` — ручная операция
над базой, без запросов к Avito.

Сборщик импортирует объявления автоматически после успешного сбора. При
ошибке сбора или импорта транзакция откатывается, а в `scan_history` остаётся
запись `failed`.

### Мультипоиск

```powershell
python avito_db.py --db avito_hunter.db search-add --name "Роутер на запчасти (Уфа)" --url "<UFA_URL>" --interval 45
python avito_db.py --db avito_hunter.db search-add --name "Роутер на запчасти (все регионы)" --url "<FED_URL>" --interval 60
```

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

При удалении поиска удаляются только его связи `listing_searches`;
объявления, `price_history`, `listing_status_history` и `scan_history`
сохраняются. Удаление выполняющегося поиска блокируется.

### Нормализация городов

```powershell
python avito_db.py --db avito_hunter.db normalize-locations --dry-run
python avito_db.py --db avito_hunter.db normalize-locations
```

Команда создаёт резервную копию и JSON-отчёт в `backups/`. Подробности — в
[COLLECTOR.md](COLLECTOR.md).

## Импорт объявлений

`avito_db.import_announcements()`:

- создаёт или обновляет `listings`;
- пишет начальную цену в `price_history` и новую запись только при изменении;
- пишет переходы статусов в `listing_status_history`;
- создаёт связи `listing_searches`;
- создаёт события Telegram в той же транзакции;
- обновляет `scan_history`.

Повторный импорт не создаёт дубликаты объявлений и повторные уведомления.

## Связанные документы

- [ARCHITECTURE.md](ARCHITECTURE.md) — место БД в процессе.
- [COLLECTOR.md](COLLECTOR.md) — какие данные пишет сборщик.
- [SECURITY.md](SECURITY.md) — таблицы секретов.
- [EXTENSIONS.md](EXTENSIONS.md) — метаданные и установка расширений.
- [MAINTENANCE.md](MAINTENANCE.md) — резервные копии и очистка.
- [DEVELOPMENT_HISTORY.md](DEVELOPMENT_HISTORY.md) — история миграций.
