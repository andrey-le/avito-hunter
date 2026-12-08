# Как создать своё расширение

Практическая инструкция: от каталога с исходниками до установки в Avito
Hunter. Подпись выполняется вашим приватным ключом
`extension-signing-key.pem`; публичный ключ уже встроен в приложение
(`TRUSTED_PUBLIC_KEYS`).

## 1. Что такое расширение

Расширение — ZIP-пакет с тремя обязательными элементами:

```text
my-extension/
├── extension.json   # манифест
├── extension.py     # entrypoint
└── README.md        # описание (необязательно, но полезно)
```

Менеджер скачивает ZIP только из GitHub Release, проверяет Ed25519-подпись
манифеста и SHA-256, распаковывает в
`<data-dir>/extensions/installed/<id>/<version>/`. Коллектор импортирует
`extension.py` и вызывает `initialize(runtime)` с уже созданными Browser,
BrowserContext и Page.

## 2. `extension.py`

Модуль должен экспортировать `EXTENSION` (экземпляр) или функцию
`create_extension()`. Обязательные атрибуты и методы:

```python
import browser_extensions


class MyExtension:
    extension_id = "example.my_extension"
    version = "1.0.0"
    description = "Example extension"

    def is_available(self) -> bool:
        return True

    def check_compatibility(self):
        return browser_extensions.CompatibilityResult(True)

    def initialize(self, runtime) -> None:
        # runtime.browser, runtime.context, runtime.page, runtime.logger
        self.title = runtime.page.title()

    def diagnostics(self) -> dict:
        return {"title": getattr(self, "title", None)}

    def shutdown(self) -> None:
        # Необязательно: вызывается проверкой совместимости.
        pass


EXTENSION = MyExtension()
```

Правила:

- `extension_id` и `version` должны совпадать с манифестом;
- не меняйте навигацию, User-Agent, прокси, launch/context kwargs и
  таймауты — runtime даёт только готовые объекты;
- ошибки `initialize()` изолируются: коллектор продолжит сбор;
- код исполняется с правами процесса коллектора, поэтому запускайте только
  свой проверенный код;
- Python-зависимости не поддерживаются (`dependencies` должен быть пустым).

## 3. `extension.json`

```json
{
  "extension_id": "example.my_extension",
  "name": "My Extension",
  "version": "1.0.0",
  "description": "Example extension",
  "author": "Your Name",
  "license": "MIT",
  "package_format_version": 1,
  "entrypoint": "extension.py",
  "python": ">=3.12",
  "playwright": ">=1.0,<2.0",
  "chromium": ">=100",
  "platforms": ["win_amd64", "linux_x86_64", "linux_aarch64"],
  "dependencies": []
}
```

`platforms` проверяется при установке; `python` и `playwright` — тоже.
`chromium` проверяется отдельной runtime-проверкой на локальной fixture.

## 4. Подпись и сборка

В репозитории есть готовый скрипт:

```powershell
python tools/sign_extension.py `
  --source .\my-extension `
  --id example.my_extension `
  --version 1.0.0 `
  --repository owner/repo `
  --key F:\MyProjects\default-workspace\extension-signing-key.pem `
  --out .\dist `
  --changelog "Initial release"
```

Скрипт:

1. проверяет манифест, entrypoint и список файлов;
2. подписывает `extension.json` (канонический JSON без поля `signature`);
3. собирает ZIP `dist/example-my_extension-1.0.0.zip`;
4. считает SHA-256 и размер;
5. подписывает запись версии каталога;
6. создаёт или обновляет `dist/catalog.json`.

Пример вывода:

```json
{
  "asset": "dist\\example-my_extension-1.0.0.zip",
  "sha256": "f8f32e63...",
  "size": 917,
  "release_tag": "example-my_extension-v1.0.0",
  "catalog": "dist\\catalog.json",
  "extension_id": "example.my_extension",
  "version": "1.0.0"
}
```

Приватный ключ не печатается и не копируется. Если ключ утерян, подписать
новые версии под текущим публичным ключом нельзя — потребуется заменить
`TRUSTED_PUBLIC_KEYS` и перевыпустить каталог.

## 5. Каталог

`catalog.json` выглядит так:

```json
{
  "schema_version": 1,
  "catalog_version": 1,
  "repository": "owner/repo",
  "updated_at": "2026-12-08T00:00:00+00:00",
  "extensions": [
    {
      "id": "example.my_extension",
      "name": "My Extension",
      "description": "Example extension",
      "author": "Your Name",
      "latest_version": "1.0.0",
      "versions": [
        {
          "version": "1.0.0",
          "release_tag": "example-my_extension-v1.0.0",
          "asset_name": "example-my_extension-1.0.0.zip",
          "sha256": "64-char-lowercase-hex",
          "signature": "base64-ed25519-signature",
          "size": 917,
          "platforms": ["win_amd64", "linux_x86_64", "linux_aarch64"],
          "python": ">=3.12",
          "playwright": ">=1.0,<2.0",
          "chromium": ">=100",
          "published_at": "2026-12-08T00:00:00+00:00",
          "changelog": "Initial release",
          "documentation": ""
        }
      ]
    }
  ]
}
```

`latest_version` обязан присутствовать в `versions`. Скрипт обновляет
`catalog_version`, `updated_at` и сортирует версии.

## 6. Публикация

1. Создайте GitHub-репозиторий, например `owner/avito-hunter-extensions`.
2. Создайте Release с тегом `example-my_extension-v1.0.0`.
3. Загрузите ZIP как Release Asset с именем
   `example-my_extension-1.0.0.zip` (имя должно совпадать с
   `asset_name`).
4. Положите `catalog.json` в репозиторий, например
   `catalog/catalog.json`, и закоммитьте.
5. Убедитесь, что `catalog_url` указывает на raw-URL этого файла.

Менеджер скачивает пакет по адресу:

```text
https://github.com/{repository}/releases/download/{release_tag}/{asset_name}
```

Поэтому `repository`, `release_tag` и `asset_name` должны точно совпадать
с опубликованным Release.

## 7. Установка

UI: **Настройки → Расширения браузера → Настройки**:

- URL каталога — raw-URL `catalog.json`;
- GitHub repository — `owner/repo`;
- «Обновить каталог»;
- вкладка «Каталог» → «Установить»;
- вкладка «Установленные» → «Включить».

Или через API:

```powershell
curl -X POST http://127.0.0.1:8000/api/browser/extensions/catalog/refresh
curl -X POST http://127.0.0.1:8000/api/browser/extensions/example.my_extension/install `
  -H "Content-Type: application/json" -d "{}"
curl -X PUT http://127.0.0.1:8000/api/browser/extensions/example.my_extension/enabled `
  -H "Content-Type: application/json" -d "{\"enabled\": true}"
```

Включение применится при следующем запуске коллектора. Кнопка
«Совместимость» запускает отдельный Chromium на локальной fixture.

## 8. Локальная проверка без GitHub

Менеджер скачивает пакеты с `github.com`, поэтому для локального теста
используйте `httpx.MockTransport` (как в тестах) или временный GitHub
Release. Пример:

```python
import json
from pathlib import Path
import httpx
import avito_db
import browser_extension_manager as m

dist = Path("dist")
catalog = json.loads((dist / "catalog.json").read_text(encoding="utf-8"))
asset = dist / "example-my_extension-1.0.0.zip"
content = asset.read_bytes()


def handler(request):
    url = str(request.url)
    if url.endswith("/catalog.json"):
        return httpx.Response(200, content=json.dumps(catalog).encode())
    if url.endswith("/" + asset.name):
        return httpx.Response(200, content=content)
    return httpx.Response(404)


db = Path("local-test.db")
conn = avito_db.connect(db)
avito_db.init_db(conn)
conn.close()
manager = m.ExtensionManager(
    db,
    data_dir=db.parent,
    http_client=httpx.Client(transport=httpx.MockTransport(handler)),
)
manager.update_settings(
    catalog_url="https://example.test/catalog.json",
    repository="owner/repo",
)
manager.refresh_catalog()
manager.install("example.my_extension", "1.0.0")
manager.set_enabled("example.my_extension", True)
print(manager.load_enabled_extensions())
```

## 9. Ограничения

- только файлы `.py`, `.json`, `.md`, `.txt`, `.lock`, `.toml`, `.yaml`,
  `.yml`, `.css`, `.js`, `.html`, `.png`, `.svg`;
- не более 200 файлов, 10 МБ на файл, 50 МБ суммарно;
- запрещены `.exe`, `.dll`, `.so`, `.bat`, `.sh` и подобные;
- Python-зависимости и приватные GitHub-репозитории не поддерживаются;
- автоматическая проверка каталога не устанавливает обновления;
- подпись подтверждает происхождение, но не безопасность кода.

## 10. Чек-лист

- [ ] `extension_id` и `version` совпадают в манифесте и модуле;
- [ ] `entrypoint` существует и заканчивается на `.py`;
- [ ] `dependencies` пустой;
- [ ] манифест подписан, ZIP собран скриптом;
- [ ] SHA-256 в каталоге совпадает с ZIP;
- [ ] `release_tag` и `asset_name` совпадают с GitHub Release;
- [ ] `latest_version` есть в `versions`;
- [ ] установка, включение и сборка проверены локально;
- [ ] приватный ключ не попал в репозиторий, ZIP или чат.
