# Обслуживание и хранение данных

Назначение: описать резервное копирование, восстановление, очистку базы,
ротацию логов и очистку `results/` и `backups/`. Пользовательская инструкция —
в [README.md](../README.md).

## Что где лежит

| Путь | Содержимое |
|---|---|
| `avito_hunter.db` | основная база: объявления, история, настройки, секреты |
| `scheduler.log` | лог планировщика |
| `scheduler_collector.log` | сырой вывод сборщика |
| `results/` | HTML, PNG, JSON и диагностика сборщика |
| `backups/` | резервные копии базы |
| `avito_hunter.lock` | файл блокировки планировщика |
| `scheduler.stop` | файл запроса остановки |
| `<db>.manual` | файл ручного вмешательства |

`results/`, `backups/`, `*.db`, `*.log`, `*.lock` исключены из Git через
`.gitignore`.

При `--data-dir`/`AVITO_DATA_DIR` эти пути находятся внутри data-dir:
`logs/`, `results/`, `diagnostics/`, `backups/`, `scheduler.stop`,
`avito_hunter.lock`. Для Docker такой каталог монтируется как volume.

## Резервное копирование

Для работающей WAL-базы используется **SQLite Backup API**, а не копирование
файла:

```python
source = sqlite3.connect("avito_hunter.db")
destination = sqlite3.connect("backups/avito_hunter_YYYYmmdd_HHMMSS.db")
source.backup(destination)
```

`maintenance.create_backup()`:

1. Создаёт `backups/<db_stem>_YYYYmmdd_HHMMSS.db` (при совпадении добавляет
   `_1`, `_2`, …).
2. Копирует согласованный снимок через `Connection.backup`, включая
   закоммиченные данные WAL.
3. Переводит копию в `journal_mode=DELETE`, чтобы она оставалась одним
   самодостаточным файлом.
4. Проверяет `PRAGMA integrity_check`; при ошибке удаляет копию и возвращает
   `MaintenanceError`.

Резервная копия создаётся:

- перед очисткой базы;
- командой `normalize-locations`;
- вручную через `POST /api/maintenance/cleanup` (перед очисткой);
- при необходимости — из кода через `maintenance.create_backup()`.

Копия содержит `app_settings.proxy_list_text` с логинами и паролями прокси
(NET-1), поэтому backups нужно хранить в защищённом месте.

### Именование

- автоматические копии: `avito_hunter_YYYYmmdd_HHMMSS.db` и
  `avito_hunter_YYYYmmdd_HHMMSS_<N>.db`;
- ручные копии с суффиксами (`..._stage8_before.db`,
  `..._normalize_locations.db`) считаются ручными и не удаляются
  автоматической ротацией.

### Восстановление

1. Остановите приложение (Ctrl+C).
2. Убедитесь, что процессы `python app.py`, `scheduler.py` и Chromium
   завершены.
3. Сохраните текущую базу на случай ошибки.
4. Скопируйте выбранную копию на место `avito_hunter.db`.
5. Удалите `avito_hunter.db-wal` и `avito_hunter.db-shm`, если они остались от
   старой базы.
6. Запустите `python app.py`; `init_db()` при необходимости применит миграции.
7. Проверьте `PRAGMA integrity_check` и отчёт `python avito_db.py report`.

Не восстанавливайте базу поверх работающего приложения: это может повредить
WAL и lock.

### Полный экспорт и импорт установки

Помимо файловых копий SQLite, в «Настройках» → «Резервное копирование и
перенос» доступен перенос всей установки одним ZIP-архивом: база, настройки
и зашифрованные секреты. Профили Telegram, их привязки и индивидуальные
фильтры входят в базу; токены профилей — в зашифрованный `secrets.enc`.
Импорт заменяет текущую установку целиком, автоматически создаёт её резервную
копию и откатывается при ошибке.

Подробное описание формата, шифрования и порядка проверки — в
[README.md](../README.md#экспорт-и-импорт-установки).

## Очистка базы

На `/settings` есть блок «Обслуживание базы» с кнопкой «Очистить базу».
Очистка выполняется только после явного подтверждения в модальном диалоге и
только через Web UI; CLI-команды и автоматической очистки нет.

### Предварительные проверки

1. Планировщик не удерживает `avito_hunter.lock`.
2. В `scan_history` нет записи со статусом `running`.
3. Создаётся резервная копия в `backups/` через SQLite Backup API.
4. Очистка выполняется в одной транзакции `BEGIN IMMEDIATE`; при любой ошибке
   выполняется `ROLLBACK`.
5. До и после очистки выполняется `PRAGMA integrity_check`.

### Что удаляется

- `listings`;
- `price_history`;
- `listing_status_history`;
- `listing_searches`;
- `scan_history`;
- `ai_analyses`;
- `telegram_outbox`;
- `telegram_delivery_history`;
- `telegram_suppressed_events`.

### Что сохраняется

- `search_queries` — URL, `enabled`, интервалы, `next_run_at`, `created_at`;
- `app_settings` — настройки приложения, глобальные Telegram-настройки,
  часовой пояс и AI-провайдер;
- `telegram_profiles` — профили Telegram (имя, Chat ID, активность,
  `bot_id`/`bot_username`/`bot_name`);
- `search_telegram_profiles` — привязки поисков к профилям и индивидуальные
  фильтры;
- `telegram_secrets` — зашифрованные Bot Token профилей (и legacy-токен);
- `ai_secrets` — зашифрованный API Key;
- `ai_profiles` — пользовательские AI-профили.

У `search_queries` сбрасываются только `last_run_at`, `last_status` и
`last_error`. `scheduler_state` очищается, но файл блокировки работающего
процесса не удаляется и планировщик принудительно не завершается.

Если планировщик работает или обнаружен активный сбор, API возвращает `409` с
понятной ошибкой, а данные не изменяются. Повторная очистка пустой базы
безопасна и создаёт ещё одну резервную копию.

Результат очистки содержит путь к резервной копии, количество удалённых
записей по каждой таблице, число сброшенных поисков, число очищенных записей
`scheduler_state` и результат `PRAGMA integrity_check`.

## Ротация логов

| Лог | Механизм | Предел по умолчанию |
|---|---|---|
| `scheduler.log` | `SafeRotatingFileHandler` | 5 МБ × 5 файлов, UTF-8 |
| `scheduler_collector.log` | ротация перед каждым сбором | 5 МБ × 5 файлов, UTF-8 |

`scheduler.log` пишет один процесс (приложение или standalone-планировщик).
`scheduler_collector.log` пишет только планировщик через stdout дочернего
процесса, поэтому ротация выполняется до запуска нового сборщика. Если файл
заблокирован (Windows) или каталог только для чтения, ротация пропускается,
запись продолжается — логи не теряются.

Лимиты применяются сразу: `apply_log_settings()` обновляет
`maxBytes`/`backupCount` существующего `RotatingFileHandler`, а
`scheduler_collector.log` читает настройки перед каждым сбором.

## Очистка `results/`

Очистка удаляет только артефакты сборщика:

- `results/page_*.html`, `page_*.png`, `page_*.json`;
- `results/page.html`, `page.png`;
- `results/announcements.json`, `report.json`;
- `results/diagnostics/page_*.html`, `page_*.png`.

По умолчанию: хранить 7 дней, не более 5 ГБ. Сначала удаляются самые старые
файлы. Файлы моложе 5 минут и файлы активного сбора не удаляются. Отсутствие
каталога, заблокированные файлы и ошибки доступа не прерывают работу
приложения. Тестовые скриншоты (`stage8_*.png`, `ui*.png`) и любые другие
файлы не затрагиваются.

## Очистка `backups/`

Автоматические копии (`<db>_YYYYmmdd_HHMMSS.db` и `..._<N>.db`) хранятся 30
дней, но всегда остаются минимум 3 последние. Дополнительно всегда
сохраняется самая свежая корректная копия. Копии с суффиксами
(`..._stage8_before.db`) считаются ручными и не удаляются. Удаление не
выполняется, если ни одна копия не проходит `PRAGMA quick_check`.

## Настройки хранения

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

### Управление из Web UI

На `/settings` в разделе «Хранение и ротация»:

- поля: размер лог-файла (МБ), число архивных логов, срок хранения `results/`
  (дней), максимальный объём `results/` (ГБ), срок хранения резервных копий
  (дней), минимум корректных копий;
- карточки состояния: размеры `scheduler.log` и `scheduler_collector.log`,
  число архивных логов, объём и число файлов `results/`, объём и число
  резервных копий, число корректных копий, время последнего обслуживания;
- кнопка «Выполнить обслуживание» с подтверждением и результатом.

### Запуск очистки

- при старте приложения (lifespan);
- после очистки базы (`POST /api/maintenance/cleanup`);
- вручную: `POST /api/maintenance/prune`.

Одновременно выполняется только одна очистка (модульная блокировка);
повторный вызов возвращает `{"skipped": "in_progress"}`. Ошибки очистки
логируются и не останавливают сбор.

### Применение настроек

- лимиты логов применяются сразу;
- сроки и объёмы `results/`/`backups/` применяются при следующем
  обслуживании (старт, очистка базы или кнопка «Выполнить обслуживание»);
- время последнего обслуживания хранится в
  `app_settings.storage_last_maintenance_at`.

## API

- `GET /api/settings/storage` — текущие значения;
- `PUT /api/settings/storage` — сохранить (валидация на сервере, 422 при
  ошибке);
- `GET /api/maintenance/status` — счётчики и `storage_state`;
- `POST /api/maintenance/prune` — выполнить обслуживание;
- `POST /api/maintenance/cleanup` — очистка базы только с
  `{"confirm": true}`.

## Связанные документы

- [DATABASE.md](DATABASE.md) — схема и таблицы.
- [SECURITY.md](SECURITY.md) — почему резервные копии нужно защищать.
- [ARCHITECTURE.md](ARCHITECTURE.md) — блокировки и жизненный цикл.
- [DEVELOPMENT_HISTORY.md](DEVELOPMENT_HISTORY.md) — этапы CP-2/CP-2.1.
