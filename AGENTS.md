# Repository Guidelines

## Project Overview

Avito Hunter is a local, single-user Python application for monitoring Avito listings. It stores listing, price, and status history in SQLite, collects public results through Chromium/Playwright, and optionally uses OpenAI-compatible AI analysis and Telegram notifications. FastAPI serves the Web UI at `http://127.0.0.1:8000`. Docker, an external database, and a frontend build are not required; AI or Telegram failures must not interrupt collection.

## Architecture & Data Flow

- `app.py` runs uvicorn/FastAPI in the main thread and, unless disabled, an `avito-scheduler` thread owned by `SchedulerManager`. `web_app.py` owns the app factory, routes, and lifespan: initialize/migrate SQLite, recover stale scans, maintain storage, and start the scheduler.
- `scheduler.py` selects due searches sequentially and launches `public_search_probe.py` as a managed child process. Only the collector opens Chromium; never run Playwright inside an HTTP handler or AI analysis inside the collector.
- The collector reads one public results page, writes diagnostics, and calls `avito_db.import_announcements()`. SQLite transactionally records listings, histories, search links, scan state, and notification events.
- After collection, the scheduler triggers bounded AI work in the `avito-ai-auto` thread and processes the Telegram outbox sequentially. These optional side effects do not determine scan success.
- SQLite in WAL mode is the source of truth. `<db>.lock` permits one scheduler; `scheduler.stop` and stop/wake events coordinate shutdown. Manual runs update `next_run_at` and wake the embedded scheduler or start `scheduler.py --once`.

Preserve these invariants:

- Searches and Telegram delivery are serial. Preserve duplicate-run protection, lock ownership, process-tree cleanup, and lifespan shutdown.
- Do not hold SQLite connections/transactions open during network calls. Enqueue Telegram events with the import transaction rather than sending from collector/import code.
- Unknown tri-state values (`None`) must not overwrite known reservation/delivery state.
- Store internal timestamps in UTC. Apply `display_timezone` only to Web UI/API output; `published_at` retains Avito's source offset and precision metadata.
- Collection normally covers one page with date sort `s=104`. Do not add CAPTCHA solving, stealth plugins, authentication bypass, or anti-bot/rate-limit bypass.

## Key Directories

- `tests/`: standalone subsystem tests; `tests/fixtures/` contains deterministic captured listing JSON.
- `templates/`: Jinja shell and markup. `index.html` switches pages with `active_page`; `listing_detail.html` is populated client-side.
- `static/js/app.js`: API helpers, page loaders/renderers, delegated events, and polling. `static/css/style.css`: CSS variables and `[data-theme="dark"]` overrides.
- `docs/`: current subsystem contracts—especially `ARCHITECTURE.md`, `DATABASE.md`, `COLLECTOR.md`, `AI.md`, `TELEGRAM.md`, `SECURITY.md`, `MAINTENANCE.md`, and `TESTING.md`. `DEVELOPMENT_HISTORY.md` is historical.

## Development Commands

Run from the repository root with the virtual environment activated.

```bash
# Setup (Linux may need: python -m playwright install --with-deps chromium)
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium

# Run and diagnose
python app.py
python app.py --no-scheduler
python app.py --show-browser
python scheduler.py --once          # performs real due-search collection
python scheduler.py --dry-run
python scheduler.py --status

# Static checks; Node is needed only for JS syntax
python -m py_compile public_search_probe.py avito_db.py maintenance.py scheduler.py scheduler_manager.py web_app.py app.py
node --check static/js/app.js

# Database inspection
python avito_db.py --db avito_hunter.db report
python avito_db.py --db avito_hunter.db search-list
```

Use `--db`/`--db-path` to isolate commands from production data. Prefer `app.py`; `web_app.py` and standalone `scheduler.py` are compatibility/diagnostic entry points. `_smoke_web.py` uses the real default database and is not an isolated test. There is no build step, linter, formatter, pytest configuration, or CI configuration.

## Code Conventions & Common Patterns

- Use flat Python modules, `from __future__ import annotations`, type hints, `pathlib.Path`, `snake_case` functions, and `PascalCase` services/errors. Identifiers are English; UI text and user-facing docs are generally Russian. No branch, commit, or review convention is documented—follow explicit team/user instructions rather than inventing one.
- Keep SQL/schema in `avito_db.py`, AI transport in `ai_provider.py`, prompt/result contracts in `ai_analysis.py`, and orchestration in `ai_analysis_service.py`/`ai_auto_analysis.py`.
- Use short-lived `avito_db.connect()` connections, context-manager transactions, and idempotent `init_db()` migrations. Connections configure rows, foreign keys, a 30-second busy timeout, and WAL.
- Reuse constructor/argument injection: scheduler managers/loggers in `create_app()`, collector runners in scheduler classes, and HTTP clients in integration functions. These are the preferred test seams.
- Concurrency uses `threading.Event`, locks, non-blocking cycle guards, and managed child processes—not asyncio. Preserve named threads and cleanup in `finally`/lifespan shutdown.
- Return structured subsystem errors such as `AIProviderError.to_dict()`, map expected API conflicts to suitable HTTP statuses, and log operational context. Leave optional integration work queued/recorded rather than failing collection.
- Never expose or log AI keys, Telegram tokens, passwords, or decrypted secrets; APIs return configured/status metadata only. Protect SQLite backups, which contain both encrypted secrets and the app password.
- Reuse vanilla-JS `api()`, `load*`/`render*`, `escapeHtml()`, formatting, icon, and delegated-event helpers. Dispatch with `ACTIVE_PAGE`, escape external text, and reuse CSS variables/component classes.
- Do not commit runtime artifacts: `*.db`, WAL/SHM files, `*.log`, `*.lock`, `results/`, or `backups/`.

## Important Files

| Path | Responsibility |
|---|---|
| `app.py`, `web_app.py` | Entry point, FastAPI factory/routes, request DB dependency, lifespan |
| `scheduler.py`, `scheduler_manager.py` | Queue, collector subprocess, locks, stop/wake, process cleanup |
| `public_search_probe.py` | Playwright extraction, diagnostics, publication lookup |
| `avito_db.py` | Schema/migrations, queries, imports, settings, localization, DB CLI |
| `ai_provider.py`, `ai_analysis.py` | OpenAI-compatible transport and versioned analysis schema |
| `ai_analysis_service.py`, `ai_auto_analysis.py` | Manual/automatic AI orchestration |
| `telegram_notifier.py` | Outbox, filters, AI hold/release, retries, delivery history |
| `maintenance.py`, `secret_store.py` | Backups/cleanup/rotation and encrypted secret persistence |
| `templates/`, `static/` | Server-rendered shell plus vanilla JS/CSS UI |
| `requirements.txt` | Sole dependency manifest |

## Runtime/Tooling Preferences

- Python 3.11+ with `venv` and `pip`; SQLite is standard-library. Install Chromium through Playwright (`--with-deps` may be needed on Linux; Alpine/musl is unsupported).
- Node.js is optional and used only for JS syntax checks. There is no frontend package manager or bundler.
- Settings and encrypted secrets live in SQLite, not `.env`. Collector-only overrides include `AVITO_BROWSER_PATH` and `AVITO_BROWSER_ARGS`.
- Defaults are loopback-only HTTP, one uvicorn worker, and headless Chromium. The UI has no authentication; treat it as local/single-user.
- Runtime data defaults to `avito_hunter.db`, scheduler logs, `results/`, and `backups/` under the repository root. Use absolute/root-derived paths rather than cwd-dependent paths.

## Testing & QA

Tests are standalone Python scripts, **not pytest modules**. They normally define `RESULTS`, `check()`, and `main() -> int`, print `PASS`/`FAIL` and `ИТОГО: N/M passed`, and exit nonzero on failure.

Run focused subsystem/caller tests first; reserve the full suite for broad integration verification.

```bash
python tests/test_db.py
python tests/test_web.py
python tests/test_scheduler.py

# Full suite: sequential because UI tests reuse fixed ports
set -e
for test in tests/test_*.py; do
    echo "=== $test ==="
    python "$test"
done
```

- Select matching `test_*_web.py`, `test_scheduler*.py`, `test_db.py`/`test_search_db.py`, and `test_*_ui.py` files for API, scheduler, persistence, and UI changes respectively.
- UI tests use local uvicorn and headless Chromium. Never run the full suite in parallel.
- Use temporary DBs, existing fixtures, fake collectors, and fake HTTP clients. Tests must not contact Avito, Telegram, or real AI providers; clean up servers, threads, browsers, and temporary files.
- UI tests may assert selectors, Russian copy, element counts, or static source fragments. Update assertions intentionally with behavior changes.
- There is no coverage threshold/tool. Verify changed behavior, isolation, deterministic cleanup, and the static checks above.
