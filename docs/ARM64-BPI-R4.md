# Проверка на BPI-R4 (Linux ARM64) в Docker

Статус: **не проверено**. Инструкция описывает, как получить реальный
результат на Banana Pi BPI-R4 (ARM64) в Docker. До выполнения этих шагов
поддержка ARM64 не заявляется; результаты Windows x64 нельзя переносить на
ARM64.

## 1. Что нужно

- BPI-R4 с 64-битным Linux (arm64/aarch64), Docker и Buildx.
- Не менее 2 ГБ свободной памяти: Chromium в headless-режиме требует
  заметно больше, чем сам Python-процесс.
- Исходники Avito Hunter на устройстве или доступ к образу, собранному для
  `linux/arm64`.

## 2. Сборка образа

Из корня репозитория:

```bash
docker buildx build --platform linux/arm64 -t avito-hunter:arm64 .
```

Если используется готовый multiarch-образ, убедитесь, что он действительно
содержит `linux/arm64`, а не только `amd64`:

```bash
docker image inspect avito-hunter:arm64 --format '{{.Architecture}}'
```

Ожидается `arm64`.

## 3. Запуск контейнера

```bash
docker run --rm -it \
  --platform linux/arm64 \
  -p 8000:8000 \
  -v "$PWD/data:/data" \
  -e AVITO_DATA_DIR=/data \
  avito-hunter:arm64
```

Web UI: `http://<ip-bpi-r4>:8000`.

## 4. Проверка Playwright и Chromium

```bash
docker run --rm --platform linux/arm64 avito-hunter:arm64 \
  python -c "from playwright.sync_api import sync_playwright; \
p = sync_playwright().start(); b = p.chromium.launch(headless=True); \
print(b.version); b.close(); p.stop()"
```

Ожидается строка с версией Chromium и код возврата 0. Ошибка
`Executable doesn't exist` означает, что Chromium для arm64 не установлен:
выполните `python -m playwright install --with-deps chromium` в образе.

## 5. Проверка менеджера расширений

```bash
docker run --rm --platform linux/arm64 -v "$PWD/data:/data" \
  -e AVITO_DATA_DIR=/data avito-hunter:arm64 \
  python tests/test_browser_extension_manager.py
```

Ожидается `ИТОГО: 35/35 passed` (или больше, если набор расширится).

```bash
docker run --rm --platform linux/arm64 -v "$PWD/data:/data" \
  -e AVITO_DATA_DIR=/data avito-hunter:arm64 \
  python tests/test_browser_extension_hardening.py
```

Ожидается `ИТОГО: 46/46 passed`. Набор включает проверку целостности,
истории операций, автоматической проверки каталога, runtime-совместимости
на локальной fixture и восстановления после перезапуска.

## 6. Проверка runtime-совместимости вручную

```bash
docker run --rm --platform linux/arm64 -v "$PWD/data:/data" \
  -e AVITO_DATA_DIR=/data avito-hunter:arm64 \
  python -c "import browser_extension_manager as m; \
mgr = m.ExtensionManager('/data/avito_hunter.db', data_dir='/data'); \
print(mgr.check_runtime_compatibility('example.extension'))"
```

Команда требует установленного расширения `example.extension`. Проверка
запускает headless Chromium на локальной fixture, не обращается к Avito и
не меняет настройки коллектора.

## 7. Что зафиксировать в отчёте

- модель устройства и версия Linux (`uname -a`);
- архитектура образа (`docker image inspect ... --format '{{.Architecture}}'`);
- версия Python и Playwright;
- версия Chromium из шага 4;
- результаты шагов 5 и 6;
- ошибки и их текст без секретов.

До получения этих данных статус ARM64/OpenWrt остаётся «не проверено».
