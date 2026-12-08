# Тестирование

Назначение: описать запуск тестов, структуру набора, фикстуры и правила
изоляции. Пользовательская инструкция — в [README.md](../README.md).

## Запуск полного набора

Тесты — самостоятельные Python-скрипты, а не pytest-модули. Каждый файл
запускается отдельно и возвращает код `1` при ошибке.

### Windows PowerShell

```powershell
$failed = @()
Get-ChildItem tests\test_*.py | ForEach-Object {
    Write-Host "=== $($_.Name) ==="
    python $_.FullName
    if ($LASTEXITCODE -ne 0) { $failed += $_.Name }
}
if ($failed.Count -gt 0) {
    Write-Host "FAILED: $($failed -join ', ')"
    exit 1
}
Write-Host "All tests passed"
```

### Linux / macOS

```bash
set -e
for test in tests/test_*.py; do
    echo "=== $test ==="
    python "$test"
done
echo "All tests passed"
```

### Один тест

```powershell
python tests\test_db.py
```

```bash
python tests/test_db.py
```

### Статические проверки

```powershell
python -m py_compile public_search_probe.py avito_db.py maintenance.py scheduler.py scheduler_manager.py web_app.py app.py
node --check static/js/app.js
```

`node --check` требует Node.js; для обычной работы приложения он не нужен.

### Проверка запуска

Эти команды не запускают браузер и не изменяют данные (кроме `--once` и
ручного запуска, которые выполняют реальный сбор):

```powershell
python app.py --help
python scheduler.py --status
python scheduler.py --dry-run
python avito_db.py --db avito_hunter.db report
python avito_db.py --db avito_hunter.db search-list
python public_search_probe.py --help
```

Реальный сбор выполняется только явно:

```powershell
python public_search_probe.py --search-id 1
python public_search_probe.py --search-id 1 --show-browser
python app.py
python app.py --show-browser
```

`python app.py` запускает Web UI и встроенный Scheduler на
`http://127.0.0.1:8000` и работает до `Ctrl+C`.

## Требования

- Python 3.11+.
- Установленные зависимости из `requirements.txt`.
- Chromium, установленный через `python -m playwright install chromium`, —
  для UI-тестов и тестов браузера.
- Тесты не требуют Docker и внешних сервисов.

## Структура набора

| Группа | Файлы |
|---|---|
| БД и миграции | `test_db.py`, `test_search_db.py`, `test_stale_scans.py` |
| Планировщик | `test_scheduler.py`, `test_scheduler_manager.py`, `test_app_lifecycle.py` |
| Web API | `test_web.py`, `test_integration.py` |
| Telegram | `test_telegram.py`, `test_telegram_filters.py`, `test_telegram_ai_score.py`, `test_telegram_ai_hold.py`, `test_telegram_ai_late_score.py`, `test_telegram_profiles.py`, `test_telegram_binding_filters.py`, `test_telegram_binding_ui.py`, `test_telegram_multi21.py`, `test_telegram_monitoring.py`, `test_telegram_proxy.py`, `test_telegram_proxy_ui.py`, `test_telegram_history_ui.py` |
| Обслуживание | `test_maintenance.py`, `test_storage_maintenance.py`, `test_storage_ui.py` |
| Перенос установки (BK-1) | `test_backup.py` |
| Диагностика логов (PL-1) | `test_logging_diagnostics.py` |
| Docker (CP-5/6.1) | `test_docker_assets.py`, `test_docker_multiarch.py` |
| Быстрый запуск (DX-1) | `test_quick_start.py` |
| Даты публикации (COLLECTOR) | `test_no_detail_fetch.py`, `test_published_at_storage.py` |
| Совместимость FastAPI (CP-4.1) | `test_fastapi_telemetry.py` |
| Статусы и города | `test_listing_status.py`, `test_location.py`, `test_first_seen_display.py` |
| Часовой пояс | `test_timezone.py`, `test_timezone_policy.py` |
| Headless и браузер | `test_headless.py`, `test_browser_experimental.py`, `test_browser_extensions.py`, `test_browser_extensions_integration.py`, `test_browser_extension_manager.py`, `test_browser_extension_hardening.py` |
| XHR 429 | `test_xhr_429_classification.py` |
| AI | `test_ai_provider.py`, `test_ai_analysis.py`, `test_ai_analysis_service.py`, `test_ai_profiles.py`, `test_ai_analyses.py`, `test_ai_auto.py` |
| AI Web API | `test_ai_web.py`, `test_ai_profiles_web.py`, `test_ai_analyses_web.py` |
| AI UI | `test_ai_ui.py`, `test_ai_profiles_ui.py`, `test_ai_analyses_ui.py`, `test_ui_ai_score.py` |
| Секреты | `test_secret_store.py` |
| Прокси (NET-1) | `test_proxy_parser.py`, `test_proxy_switching.py`, `test_proxy_security.py`, `test_proxy_collector.py`, `test_proxy_browser.py`, `test_proxy_api.py`, `test_proxy_ui.py` |
| Интервал (NET-2) | `test_schedule_jitter.py`, `test_schedule_jitter_ui.py` |
| Каталог данных (CP-3) | `test_app_paths.py`, `test_data_dir.py` |
| Поиски и Telegram-настройки | `test_search_telegram_settings.py`, `test_search_telegram_web.py`, `test_search_telegram_ui.py` |
| UI-каркас и темы | `test_ui_theme.py`, `test_ui_shell.py`, `test_ui_pages.py`, `test_ui_stage8.py` |
| Dashboard | `test_dashboard_ui.py`, `test_dashboard_events.py`, `test_dashboard_events_ui.py`, `test_dashboard_overview.py`, `test_dashboard_compact.py` |
| Объявления | `test_listings_page.py`, `test_listings_compact.py` |
| Поиски | `test_searches_ui.py`, `test_searches_actions_ui.py` |
| Планировщик UI | `test_scheduler_ui.py` |
| Настройки | `test_settings_page.py` |

## Фикстуры

| Файл | Содержимое |
|---|---|
| `tests/fixtures/listings_40.json` | 40 объявлений для базовых тестов |
| `tests/fixtures/search2_20.json` | 10 общих + 10 новых объявлений для второго поиска |
| `tests/fixtures/ufa_40.json` | 40 объявлений уфимской выдачи |

## Правила изоляции

- Каждый тест использует отдельную временную БД (`tests/_test_*.db`,
  `tests/_ui_*.db`) и удаляет её после завершения.
- Тесты не читают и не изменяют production-базу `avito_hunter.db`.
- Реальные запросы к Avito не выполняются.
- Реальные запросы к Telegram Bot API не выполняются: HTTP-клиент
  подменяется mock-объектом.
- Реальные запросы к AI-провайдерам не выполняются: используется fake HTTP
  client.
- Сборщик в тестах планировщика подменяется fake runner; Playwright не
  запускается, кроме UI-тестов, которые работают с локальным uvicorn и
  headless Chromium.
- UI-тесты поднимают локальный сервер на свободном порту и используют
  временную БД.
- Тесты не должны зависеть от порядка запуска и от данных production-базы.
- Секреты в тестах — фиктивные строки; реальные токены не используются.

## Формат вывода

Каждый тест печатает строки `PASS`/`FAIL` и итог:

```text
ИТОГО: 42/42 passed
```

При наличии ошибок печатается список `FAILED` и возвращается код `1`.

## Что проверяется

- схема SQLite, миграции, импорт, история цен и статусов;
- очередь планировщика, блокировки, остановка, восстановление зависших
  сканов;
- Web API, страницы, навигация, темы;
- Telegram: профили, привязки, outbox, индивидуальные фильтры, повторы,
  AI-балл, отложенная отправка, поздние AI-события, мониторинг, история
  доставки, безопасный повтор и миграция подавлений;
- AI-провайдер, профили, схема результата, ручной и автоматический анализ;
- секреты: шифрование, формат `AHSE`, ошибки, отсутствие утечек;
- прокси: парсер, режимы, переключение, проверка, журнал, отсутствие
  credentials в логах и истории;
- интервал: случайное отклонение, 0 — точный интервал, защита от
  отрицательного next_run_at;
- каталог данных: приоритеты путей, `--data-dir`/`AVITO_DATA_DIR`,
  отсутствие записи в корень проекта, сохранность БД, секретов и прокси;
- хранение и ротация: `results/`, `backups/`, логи;
- полный экспорт/импорт установки: ZIP, manifest, контрольные суммы,
  шифрование секретов, откат при ошибке;
- Docker: архитектурная нейтральность, compose, `.dockerignore`, `/health`;
- быстрый запуск: `start.sh`/`start.bat`, аргументы, отсутствие `.venv`;
- даты публикации: только поисковая выдача, `NULL` без даты, `~` в UI;
- совместимость FastAPI/OpenTelemetry: отключение встроенного OTel-логирования;
- часовой пояс, статусы, города, XHR 429;
- headless и экспериментальные настройки браузера;
- Browser Extensions: пустой реестр, несколько компонентов, недоступность,
  несовместимость, ошибки, идемпотентность и редактирование секретов;
- интеграция Browser Extensions с реальным Playwright: локальная HTML-страница,
  Browser/Context/Page, безопасная операция, Super-Debug JSON и запуск
  коллектора без расширений;
- менеджер расширений: каталог, кэш, подпись, SHA-256, ZIP-валидация,
  установка, включение, обновление, откат, удаление и API;
- BEXT-4.1: полная история операций, проверка целостности (изменённые,
  удалённые и добавленные файлы, изменённый манифест), автоматическая
  проверка каталога и отсутствие автоустановки, runtime-совместимость на
  локальной fixture, конкурентные установки/обновления, восстановление
  после прерванной установки и аварийного переключения версии.

## Связанные документы

- [ARCHITECTURE.md](ARCHITECTURE.md) — компоненты.
- [EXTENSIONS.md](EXTENSIONS.md) — каталог и пакеты расширений.
- [DATABASE.md](DATABASE.md) — схема.
- [SECURITY.md](SECURITY.md) — секреты.
- [DEVELOPMENT_HISTORY.md](DEVELOPMENT_HISTORY.md) — исторические счётчики
  тестов.
