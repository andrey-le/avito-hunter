# Browser Extensions

Назначение: описать каталог, формат пакетов, подпись, установку, обновление,
откат и публикацию расширений Playwright для Avito Hunter.

Расширения — необязательные компоненты. Без них коллектор работает как
раньше. Production-точка создания Browser/BrowserContext остаётся одна —
`public_search_probe.main()`.

## 1. Репозиторий расширений

Каталог и ZIP-пакеты публикуются в отдельном GitHub-репозитории:

```text
andrey-le/avito-hunter-extensions/
├── catalog/
│   └── catalog.json
├── extensions/
│   └── example-extension/
│       ├── README.md
│       └── extension.json
└── Releases/
    ├── example-extension-v1.0.0/
    │   └── example-extension-1.0.0.zip
    └── example-extension-v1.1.0/
        └── example-extension-1.1.0.zip
```

ZIP-архивы хранятся только в GitHub Releases, не в Git-истории. Установка
идёт только из опубликованного Release Asset, не из ветки `main`.

## 2. Каталог

`catalog/catalog.json`:

```json
{
  "schema_version": 1,
  "catalog_version": 1,
  "repository": "andrey-le/avito-hunter-extensions",
  "updated_at": "2026-12-08T00:00:00+00:00",
  "extensions": [
    {
      "id": "example.extension",
      "name": "Example Extension",
      "description": "Example Playwright extension",
      "author": "Avito Hunter",
      "latest_version": "1.0.0",
      "versions": [
        {
          "version": "1.0.0",
          "release_tag": "example-extension-v1.0.0",
          "asset_name": "example-extension-1.0.0.zip",
          "sha256": "64-char-lowercase-hex",
          "signature": "base64-ed25519-signature",
          "size": 12345,
          "platforms": ["win_amd64", "linux_x86_64", "linux_aarch64"],
          "python": ">=3.12",
          "playwright": ">=1.65,<2.0",
          "chromium": ">=120",
          "published_at": "2026-12-08T00:00:00+00:00",
          "changelog": "Initial release",
          "documentation": "https://github.com/.../README.md"
        }
      ]
    }
  ]
}
```

Правила:

- `schema_version` — 1;
- `id` уникален и неизменяем;
- версии — Semantic Versioning;
- `latest_version` обязан присутствовать в `versions`;
- `sha256` — SHA-256 ZIP-файла;
- `signature` — Ed25519-подпись канонического JSON версии без поля
  `signature`;
- `platforms` — `win_amd64`, `linux_x86_64`, `linux_aarch64`,
  `macos_arm64`, `macos_x86_64`;
- `python` и `playwright` — ограничения вида `>=3.12`, `>=1.65,<2.0`;
- `chromium` фиксируется в каталоге и диагностике; в первой версии
  менеджер проверяет Python и Playwright, а Chromium оставляет
  информационным.

Каталог кэшируется в `<data-dir>/extensions/cache/catalog.json`. При
недоступности GitHub используется последний успешный кэш; установленные
расширения продолжают работать.

## 3. Формат ZIP

```text
example-extension-1.0.0.zip
├── extension.json
├── extension.py
├── README.md
└── requirements.lock
```

`extension.json`:

```json
{
  "extension_id": "example.extension",
  "name": "Example Extension",
  "version": "1.0.0",
  "description": "Example Playwright extension",
  "author": "Avito Hunter",
  "license": "MIT",
  "package_format_version": 1,
  "entrypoint": "extension.py",
  "python": ">=3.12",
  "playwright": ">=1.65,<2.0",
  "chromium": ">=120",
  "platforms": ["win_amd64", "linux_x86_64", "linux_aarch64"],
  "dependencies": [],
  "signature": "base64-ed25519-signature"
}
```

`signature` — Ed25519-подпись канонического JSON манифеста без поля
`signature`.

Модуль `entrypoint` должен экспортировать `EXTENSION` (экземпляр
`BrowserExtension`) или функцию `create_extension()`. `extension_id` и
`version` модуля должны совпадать с манифестом.

В первой версии расширения с Python-зависимостями не устанавливаются:
`dependencies` должен быть пустым. Это осознанное ограничение, чтобы не
запускать `pip install` в основном окружении.

## 4. Проверка ZIP

До распаковки проверяются:

- абсолютные пути и `..`;
- обратные слэши;
- символические ссылки;
- дублирующиеся пути;
- зашифрованные записи;
- запрещённые расширения (`.exe`, `.dll`, `.so`, `.bat`, `.sh` и т.п.);
- количество файлов (не более 200);
- размер одного файла (не более 10 МБ);
- суммарный распакованный размер (не более 50 МБ);
- коэффициент сжатия (не более 100);
- наличие `extension.json`.

При ошибке установка полностью отменяется, временный каталог удаляется.

## 5. Ключи и подпись

Используется Ed25519. Публичный ключ встроен в
`browser_extension_manager.TRUSTED_PUBLIC_KEYS`. Закрытый ключ хранится
только у администратора и не попадает в приложение, ZIP или публичный
репозиторий.

Генерация ключей:

```bash
python - <<'PY'
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
import base64

key = Ed25519PrivateKey.generate()
private = key.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
)
public = key.public_key().public_bytes(
    serialization.Encoding.Raw,
    serialization.PublicFormat.Raw,
)
open("extension-signing-key.pem", "wb").write(private)
print(base64.b64encode(public).decode())
PY
```

Публичный ключ замените в `TRUSTED_PUBLIC_KEYS`. Для ротации добавьте новый
ключ в список, опубликуйте пакеты с новой подписью и удалите старый ключ
после перехода.

Подпись версии каталога и манифеста:

```python
import base64, json
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()

key = serialization.load_pem_private_key(
    open("extension-signing-key.pem", "rb").read(), password=None
)
payload = canonical({k: v for k, v in entry.items() if k != "signature"})
entry["signature"] = base64.b64encode(key.sign(payload)).decode()
```

## 6. Ручная публикация

1. Подготовьте каталог расширения и `extension.json`.
2. Соберите ZIP с `extension.json`, `extension.py`, `README.md`.
3. Вычислите SHA-256 ZIP.
4. Подпишите манифест и запись версии каталога.
5. Создайте GitHub Release с тегом `example-extension-v1.0.0`.
6. Загрузите ZIP как Release Asset с именем
   `example-extension-1.0.0.zip`.
7. Обновите `catalog/catalog.json` (версия, тег, asset, SHA-256, подпись,
   платформы, ограничения).
8. Закоммитьте каталог и опубликуйте Release.

CI/CD не обязателен. Пакеты должны проходить ручную проверку перед
публикацией: подпись подтверждает происхождение, но не безопасность кода.

Пошаговая инструкция по созданию своего расширения и готовый скрипт
подписи: [EXTENSION-AUTHORING.md](EXTENSION-AUTHORING.md) и
`tools/sign_extension.py`.

## 7. Установка, обновление, откат

UI: **Настройки → Расширения браузера**.

- «Каталог» — доступные расширения, версии, совместимость, подпись.
- «Установленные» — версии, включение, обновление, откат, удаление,
  диагностика и проверка совместимости.
- «Обновления» — доступные обновления.
- «История» — все операции менеджера.
- «Настройки» — URL каталога, repository, интервал проверки, ручное
  обновление.

Установка не включает расширение автоматически. Включение и отключение
сохраняются в SQLite и применяются при следующем запуске коллектора.
Обновление и откат переключают активную версию, предыдущая версия остаётся
на диске. Удаление активной версии запрещено, пока расширение включено.

### История операций

`browser_extension_operations` фиксирует `catalog_refresh`, `install`,
`enable`, `disable`, `update`, `rollback`, `uninstall` и `remove_version`.
Для каждой записи сохраняются `extension_id`, исходная и целевая версии,
`created_at`/`finished_at`, `status`, `error`, `source` (`ui`, `api`,
`background`) и `duration_ms`. Секреты и содержимое ZIP не сохраняются.
История доступна в UI и через `GET /api/browser/extensions/operations`.

### Проверка целостности

При установке для каждого файла версии сохраняется SHA-256 в
`browser_extension_installations.files_json`. Перед загрузкой компонента
коллектор повторно проверяет подпись манифеста и хэши файлов: изменённые,
удалённые и добавленные файлы блокируют загрузку, ошибка попадает в
`browser_extensions.load_errors` Super-Debug, а сбор продолжается.
Проверка работает после перезапуска приложения, потому что опирается на
SQLite, а не на состояние процесса.

### Автоматическая проверка каталога

Фоновый `CatalogWatcher` раз в минуту проверяет, истёк ли
`check_interval_minutes` с `last_sync_at`, и обновляет каталог. Скачивание
защищено процессным lock: UI, API и watcher не обращаются к GitHub
одновременно. При ошибке остаётся последний успешный кэш, установленные
расширения не затрагиваются. Автоматическая проверка не устанавливает
обновления — это делает только пользователь.

### Проверка совместимости

`POST /api/browser/extensions/{id}/compatibility-check` запускает отдельный
headless Chromium на локальной fixture `extension_fixture.html`,
инициализирует компонент с реальными Browser/Context/Page, проверяет
доступность API Playwright, версию Chromium и корректное завершение.
Avito и внешние сайты не используются, настройки коллектора не меняются.

## 8. Хранение

```text
<data-dir>/extensions/
├── downloads/
├── installed/<extension_id>/<version>/
├── active/
├── cache/catalog.json
└── metadata/
```

Метаданные установок, включение, хэши файлов и операции хранятся в SQLite:
`browser_extension_installations`, `browser_extension_operations`,
`browser_extension_repository_settings`, `browser_extension_settings`.
ZIP-файлы в SQLite не хранятся.

## 9. API

```text
GET    /api/browser/extensions
GET    /api/browser/extensions/catalog
POST   /api/browser/extensions/catalog/refresh
POST   /api/browser/extensions/{id}/install
PUT    /api/browser/extensions/{id}/enabled
POST   /api/browser/extensions/{id}/update
POST   /api/browser/extensions/{id}/rollback
DELETE /api/browser/extensions/{id}
GET    /api/browser/extensions/{id}/diagnostics
POST   /api/browser/extensions/{id}/compatibility-check
GET    /api/browser/extensions/operations
GET    /api/browser/extensions/settings
PUT    /api/browser/extensions/settings
```

Заголовок `X-Extension-Source: ui` помечает операции, инициированные из
интерфейса; без него источник — `api`. Ответы не содержат токенов,
закрытых ключей и credentials прокси.

## 10. Ограничения первой версии

- Приватные GitHub-репозитории и PAT не поддерживаются; используется
  публичный HTTPS-каталог.
- Расширения с Python-зависимостями не устанавливаются.
- Chromium-ограничение проверяется отдельным запуском на локальной fixture,
  но не влияет на обычный сбор.
- Автоматическая проверка каталога по интервалу не устанавливает обновления;
  обновление выполняет пользователь.
- Код расширения исполняется с правами процесса коллектора. Доверяйте
  только проверенным пакетам из официального каталога.

Проверка на Linux ARM64 (BPI-R4, Docker): [ARM64-BPI-R4.md](ARM64-BPI-R4.md)
— статус «не проверено».
