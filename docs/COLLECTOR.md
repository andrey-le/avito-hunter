# Сбор объявлений Avito

Назначение: описать, как Avito Hunter собирает публичную поисковую выдачу
через Chromium и Playwright, какие данные извлекает и какие ограничения
соблюдает. Пользовательская инструкция — в [README.md](../README.md).

## Принципы

- Сбор идёт по **публичной** поисковой выдаче Avito.
- За один запуск обрабатывается **одна страница**.
- Пагинация не используется: следующая страница фиксируется, но переход на неё
  не выполняется.
- Не используются сторонние API, stealth-плагины, подмена отпечатков браузера,
  прокси, CAPTCHA-solving и обход авторизации.
- При ограничении доступа (HTTP 401/403/429 основного документа, CAPTCHA,
  требование входа) сбор останавливается и сохраняет диагностику.
- Селекторы привязаны к фактической разметке Avito на дату проверки и могут
  измениться.

## Playwright и Chromium

### Выбор браузера

По умолчанию используется Chromium, установленный Playwright:

- Windows: дополнительно выполняется исторический автопоиск
  `%LOCALAPPDATA%\Chromium`, `%PROGRAMFILES%\Chromium`, Chrome и
  `chromium`/`chrome` в `PATH`;
- Linux и macOS: системный Chromium **не выбирается автоматически** — только
  встроенный браузер Playwright.

Явно указать браузер:

```bash
python public_search_probe.py "<URL>" --browser-path "/usr/bin/chromium"
```

```bash
export AVITO_BROWSER_PATH="/usr/bin/chromium"   # Linux/macOS
set AVITO_BROWSER_PATH=C:\path\to\chrome.exe     # Windows (cmd)
```

Если `%TEMP%` недоступен для записи (некоторые конфигурации Windows),
сборщик автоматически использует `.tmp` в корне проекта для артефактов
Playwright. Это предотвращает `EPERM ... mkdtemp` при запуске Chromium.

### Дополнительные аргументы Chromium
Переменная `AVITO_BROWSER_ARGS` передаёт аргументы через запятую:

```bash
export AVITO_BROWSER_ARGS="--disable-gpu,--lang=ru-RU"
```

Особенности:

- на Linux по умолчанию добавляется `--disable-dev-shm-usage`;
- в видимом режиме добавляется `--start-maximized`;
- `--no-sandbox` **не добавляется автоматически**; его можно передать только
  явно;
- пустая переменная игнорируется;
- повторяющиеся аргументы удаляются.

### Headless и видимое окно

- Обычный режим — `headless=True`, окно Chromium не появляется.
- `--show-browser` включает видимое окно. Это диагностический режим.
- В Web UI есть экспериментальная настройка «Показывать окно браузера при
  автоматическом сборе»; она действует на автоматические сборы планировщика.
- На Linux видимый режим требует `DISPLAY` или `WAYLAND_DISPLAY`. Если их нет,
  сборщик не переключается молча в headless, а сообщает об ошибке.

### Ручная пауза при проверке

В видимом режиме при обнаружении CAPTCHA/интерактивной проверки сборщик может
приостановиться:

1. Окно браузера остаётся открытым, состояние сохраняется в
   `results/manual_state.json`.
2. В `app_settings` фиксируется состояние `waiting` и причина.
3. На странице «Планировщик» появляется баннер с кнопками «Продолжить» и
   «Отменить сбор».
4. Действие передаётся через файл `<db>.manual`.
5. Ожидание ограничено `--manual-timeout-seconds` (по умолчанию 600 с).

Автоматического решения CAPTCHA нет. Если пользователь не вмешался, сбор
завершается по таймауту.

## Алгоритм сбора

1. Принимает URL поисковой выдачи или `--search-id` сохранённого поиска.
2. Добавляет параметр сортировки по дате `s=104`, сохраняя остальные
   параметры URL.
3. Открывает страницу в Chromium.
4. Ждёт `domcontentloaded`, пытается дождаться `networkidle`, затем ждёт
   появления карточек `[data-marker="item"]`.
5. Собирает **одну страницу**.
6. Фиксирует наличие следующей страницы, но не переходит на неё.
7. Извлекает ID, заголовок, цену, местоположение, ссылку, описание,
   primary-дату и кандидатов даты, резерв и доставку.
8. Удаляет дубли по `data-item-id` в пределах страницы.
9. Сохраняет JSON страницы, общий JSON, отчёт, HTML/PNG и импортирует
   объявления в SQLite с привязкой к поиску.
10. Печатает статистику страницы, отчёт БД, отчёт по поиску, новые,
    зарезервированные и актуальные предложения.

## Аргументы сборщика

| Аргумент | По умолчанию | Назначение |
|---|---|---|
| `url` | — | URL одной страницы выдачи (если не используется `--search-id`) |
| `--search-id` | — | ID сохранённого поиска из `search_queries` |
| `--results-dir` | `results` | Каталог для HTML, PNG и JSON |
| `--diagnostics-dir` | `results/diagnostics` | Каталог диагностических HTML/PNG |
| `--db-path` | `avito_hunter.db` | Путь к SQLite |
| `--timezone` | `display_timezone` из базы | IANA-часовой пояс для относительных дат |
| `--timeout-ms` | `45000` | Таймаут навигации и ожиданий, мс |
| `--wait-ms` | `5000` | Дополнительное ожидание после загрузки, мс |
| `--page-delay-ms` | `5000` | Пауза между страницами; в режиме одной страницы не используется |
| `--max-pages` | `1` | Сколько страниц собирать; больше 1 ограничивается единицей |
| `--browser-path` | встроенный Chromium Playwright | Путь к `chrome.exe` / Chromium |
| `--show-browser` | выключено | Показать окно Chromium |
| `--user-agent` | пусто | Переопределить User-Agent |
| `--manual-timeout-seconds` | `600` | Ожидание ручного вмешательства |
| `--manual-action-file` | `<db>.manual` | Файл сигнала «Продолжить»/«Отменить» |
| `--debug-dom` | выключено | Печать инвентаря DOM |
| `--print-limit` | `10` | Сколько объявлений печатать в консоль |
| `--proxy-index` | — | Индекс прокси в `proxy_list_text` (NET-1) |
| `--super-debug` | выключено | Включить Super-Debug для этого запуска |

Параметр `--show-browser` передаётся по цепочке
`app.py`/`scheduler.py` → `SchedulerManager` → `CollectorRunner` →
`public_search_probe.py`.

`AVITO_BROWSER_EXTENSIONS` — не CLI-аргумент, а переменная окружения
дочернего процесса: список ID встроенных/тестовых Browser Extensions через
запятую. Установленные расширения включаются через UI/API и хранятся в
SQLite; для них переменная не требуется. Пустое значение выключает только
встроенные компоненты.

## Извлечение данных

### Селекторы

Проверено на тестовом URL 2026-12-02.

| Элемент | Фактический селектор / признак |
|---|---|
| Карточка | `div[data-marker="item"]`, `data-item-id`, `id="i<id>"` |
| Контейнер выдачи | `[data-marker="catalog-serp"]` |
| Заголовок | `a[data-marker="item-title"]` |
| Ссылка | `href` у `[data-marker="item-title"]` |
| Цена | `[data-marker="item-price"]`, `meta[itemprop="price"]` |
| Валюта | `meta[itemprop="priceCurrency"]` |
| Местоположение | `img[alt]` (именительный падеж), резерв — `[data-marker="item-location"]` и `title` ссылки |
| Описание | `p` внутри `[class*="bottomBlock"]` |
| Дата | `[data-marker="item-date"]` |
| Резерв | бейдж `[class*="galleryBadge"]` с текстом `Забронировано` |
| Доставка Авито | `[data-marker="item-image"] svg[data-icon-name="delivery"]` |
| Следующая страница | `[data-marker="pagination-button/nextPage"]` |
| Счётчик в `<title>` | текст `<title>`, например `40 объявлений` |
| Элемент `page-title/count` | `[data-marker="page-title/count"]` — отдельный, может быть несогласован |
| JSON-LD дата | `script[type="application/ld+json"]` → `offers.offers[].validFrom` |

### Схема объявления

```json
{
  "id": "8554036500",
  "title": "Роутер TP-Link Archer AX53 Wi-Fi 6",
  "price": 1000,
  "price_text": "1 000 ₽",
  "currency": "RUB",
  "location": "Белгороде",
  "link": "https://www.avito.ru/belgorod/...",
  "description": "Роутер TP-Link Archer AX53 Wi-Fi 6...",
  "published_at": "2026-11-29T00:00:00+05:00",
  "published_at_text": "3 дня назад",
  "published_at_precision": "day",
  "published_at_source": "item-date",
  "published_at_confidence": "high",
  "date_candidates": [
    {
      "published_at": "2026-11-29T00:00:00+05:00",
      "text": "3 дня назад",
      "precision": "day",
      "source": "item-date",
      "confidence": "high"
    }
  ],
  "reserved": true,
  "reserved_text": "Забронировано",
  "shipping_available": true,
  "ready_to_ship": null,
  "shipping_text": "Доставка от 1 дня",
  "delivery_avito": true
}
```

Поля:

- `id` — `data-item-id` карточки (резервно — из `id`/ссылки);
- `title` — текст `[data-marker="item-title"]`;
- `price` — число из `meta[itemprop="price"]` (резервно — цифры из текста);
- `price_text` — отображаемая цена;
- `currency` — `RUB` из `meta[itemprop="priceCurrency"]`;
- `location` — сначала из `alt` изображения карточки; если `alt` отсутствует
  или не совпадает с заголовком — из `[data-marker="item-location"]`; если
  пуст — из `title`-атрибута ссылки;
- `link` — абсолютная ссылка из `[data-marker="item-title"]`;
- `description` — `p` внутри `[class*="bottomBlock"]`;
- `published_at` — primary ISO-дата из видимой даты карточки; `null`, если
  видимой даты нет;
- `published_at_text` — исходный видимый текст Avito;
- `published_at_precision` — `minute`, `hour`, `day`, `week`, `month`, `year`
  или `null`;
- `published_at_source` — `item-date` для primary-даты или `null`;
- `published_at_confidence` — `high` для primary-даты или `null`;
- `date_candidates` — все найденные кандидаты, включая `json_ld.validFrom` с
  `confidence: low`;
- `reserved` — `true` при бейдже `Забронировано`/`Зарезервировано`, `false`
  только при явном подтверждении отсутствия, иначе `null`;
- `reserved_text` — исходная надпись о резервировании;
- `shipping_available` — `true`/`false`/`null` по явным признакам доставки;
- `ready_to_ship` — `true`/`false`/`null` по явным признакам готовности;
- `shipping_text` — исходная надпись о доставке;
- `delivery_avito` — legacy-флаг наличия иконки Avito-доставки.

### Резервирование

- `is_reserved = true` — только при явном бейдже
  `Забронировано`/`Зарезервировано`.
- `is_reserved = false` — только при явном подтверждении отсутствия
  резервирования.
- `is_reserved = NULL` — статус неизвестен; отсутствие бейджа **не** считается
  доказательством отсутствия резервирования.
- `reserved_at` — первое обнаружение резервирования; при повторных переходах
  не перезаписывается.
- Переходы `false → true` и `true → false` пишутся в
  `listing_status_history`.
- Зарезервированные объявления остаются в базе, но исключаются из списка
  актуальных предложений.

### Доставка и готовность к отправке

- `shipping_available` — `true` при явных «Доставка от…», «Только доставка»,
  «Авито Доставка», «Возможна доставка»; `false` при «Доставки нет»,
  «Без доставки», «Не отправляю»; иначе `NULL`.
- `ready_to_ship` — отдельный признак готовности. В текущей разметке явных
  фраз «Готов к отправке»/«Отправлю сразу» не найдено, поэтому значение
  `NULL`, а не `false`.
- `shipping_text` — исходная найденная надпись о доставке.
- `shipping_available` и `ready_to_ship` обновляются независимо; готовность не
  выводится из факта доставки.
- При повторном обнаружении известные значения не затираются `NULL`: новое
  значение применяется только если оно достоверно известно.

### Отображение статуса в Web UI

В Web UI используется одна компактная колонка «Статус» с цветовой точкой и
подсказкой при наведении. Отдельных колонок «Резерв» и «Доставка» нет.

| Цвет | Условие | Подпись |
|---|---|---|
| Красный | `is_reserved = true` | Зарезервировано |
| Зелёный | `is_reserved = false` или `NULL`, `shipping_available = true` | Доставка есть |
| Жёлтый | `is_reserved = false` или `NULL`, `shipping_available = false` или `NULL` | Без доставки |

Приоритеты:

- `is_reserved = true` — всегда красный, даже если доставка неизвестна;
- `is_reserved = false` или `NULL` + `shipping_available = true` — зелёный;
- `is_reserved = false` или `NULL` + `shipping_available = false` или
  `NULL` — жёлтый;
- `is_reserved = NULL` и `shipping_available = NULL` для отображения
  считаются `false`;
- исходные значения `NULL` в SQLite не меняются;
- глобальные и индивидуальные Telegram-фильтры продолжают работать по
  исходным значениям (`reservation = true` и `delivery = false`), а не по
  визуальной интерпретации.

Индикатор отображается на главной странице, в общем списке объявлений и в
карточке объявления. Подсказка формируется на сервере в
`avito_db.listing_status()`.

На главной странице в блоке «Новые объявления» показывается дата и время
публикации (`listings.published_at`), а не дата первого обнаружения
(`first_seen_at`). Если `published_at` нет, выводится видимый текст Avito
(`published_at_text`), иначе «—».

### Названия городов

Avito отдаёт город в разных падежах: `alt` изображения карточки — в
именительном (`"<title>, Новокузнецк"`), видимый
`[data-marker="item-location"]` и `title` ссылки — часто в предложном
(`Новокузнецке`, `в Новокузнецке`). Сборщик сначала берёт `alt`, поэтому новые
объявления сохраняются в именительном падеже. Если `alt` нет, значение из
`item-location`/`title` проходит через `avito_db.normalize_location()` —
точный поиск по курируемому списку известных городов. Это не алгоритм
склонения: составные названия, дефисы, нестандартные окончания и неизвестные
значения возвращаются без изменений.

Для уже сохранённых записей есть безопасная нормализация:

```powershell
# Предпросмотр: ничего не записывает
python avito_db.py --db avito_hunter.db normalize-locations --dry-run

# Применение: сначала создаёт резервную копию и JSON-отчёт,
# затем обновляет только известные предложные формы
python avito_db.py --db avito_hunter.db normalize-locations
```

Команда создаёт `backups/<db>_<timestamp>_normalize_locations.db` и
`backups/<db>_<timestamp>_normalize_locations.json` (пары `old` → `new`).
Корректные именительные значения не меняются. Массовую замену в production
базе следует выполнять только после проверки `--dry-run`.

## Сортировка по дате

Фактическое меню:

- `[data-marker="sort/title"]` — кнопка «Сортировка»;
- `[data-marker="sort/dropdown"]` — выпадающее меню;
- `[data-marker="sort/custom-option(104)"]` — пункт «По дате».

После выбора «По дате» URL получает параметр `&s=104`. Модуль устанавливает
`s=104` программно, сохраняя остальные параметры URL. Проверка: в URL есть
`s=104`, а на странице отображается «По дате». Дополнительно проверяется
порядок дат на странице.

## Пагинация

Фактический механизм:

- `[data-marker="pagination-button/nextPage"]` — ссылка на следующую страницу;
- URL следующей страницы содержит `p=2`, `p=3` и сохраняет `s=104`;
- на проверенной широкой выдаче — по 50 карточек на страницу.

Модуль фиксирует `next_page_url` в `page_1.json`, но **не переходит** на неё:
`--max-pages` ограничен единицей. Причина — Avito отвечает 429 на дальнейшие
запросы, а обход ограничений не применяется.

Историческая проверка (до ограничения режима): на широкой категории удалось
собрать 3 страницы по 50 карточек — 150 карточек, 147 уникальных, 3 дубля.
Повторный живой запуск упёрся в HTTP 429 на странице 2; код корректно
остановился. Поэтому текущий режим — одна страница.

## HTTP 403/429 и XHR-диагностика

### Блокировки

Сборщик останавливается и возвращает код `2`, если:

- финальный HTTP-статус основного документа `401`, `403` или `429`;
- URL содержит `captcha`, `blocked`, `firewall` или `/login`;
- в видимом тексте найдены характерные фразы блокировки/CAPTCHA;
- найдены видимые элементы CAPTCHA;
- карточек нет и есть признаки требования авторизации.

При блокировке сохраняются HTML, PNG и JSON с `blocked: true` и
`block_reason`. Обход защиты не выполняется.

### Пауза при CAPTCHA

Если блокировка классифицирована как CAPTCHA (`block_detection.classify_block`),
планировщик откладывает следующий запуск этого поиска на время, заданное в
«Экспериментальных» (`browser_captcha_pause_minutes`, 0–1440 минут, по
умолчанию 0 — выключено). Пауза не сокращает обычный интервал: следующий запуск
наступает через `max(интервал поиска, пауза)`. Блокировка по IP (403/429) и
прочие ошибки паузу не включают. Это снижение нагрузки, а не обход защиты:
сборщик по-прежнему останавливается на блокировке, а классификатор вынесен в
`block_detection.py`, чтобы планировщик не импортировал Playwright.

Если карточек нет, но признаков блокировки не найдено, модуль сохраняет
артефакты, пишет `missing_selectors` и возвращает код `5`.

### HTTP 439

На странице 1 в одном запуске было два ответа основного документа:
`439 → 200`. `page.goto()` возвращал первый ответ (439), но затем документ
отдавал 200, и карточки успешно рендерились. Поэтому 439 — промежуточный
ответ, а не финальная блокировка. Модуль сохраняет:

- `initial_http_status`;
- `http_status` (финальный ответ);
- `document_statuses`;
- `document_responses` со `status`, `url`, `resource_type` и `received_at`;
- `http_439_observed`;
- `http_439_interpretation`.

Решение о блокировке принимается по финальному статусу и фактическому
содержимому. 439 сам по себе не объявляется блокировкой.

### HTTP 429

Если 429 приходит на основной документ, сбор останавливается. Если 429
приходит на XHR, но документ 200 и карточки есть, данные сохраняются, а
ограничение фиксируется отдельно.

**Классификация XHR 429.** Отдельный XHR/fetch 429 — диагностическое
предупреждение, а не фатальная ошибка сбора:

- попадает в `warnings` страницы;
- в `scan_history.errors` сохраняется с префиксом
  `warning: XHR/fetch returned 429; no retry attempted`;
- статус сбора остаётся `success`, если документ загрузился и карточки
  извлечены;
- если из-за вспомогательного запроса не получены необходимые данные
  (например, `cards did not appear`), это остаётся настоящей ошибкой;
- Dashboard показывает успешный сбор с предупреждением жёлтым бейджем
  «предупреждение» рядом с зелёным «успех», а не красной ошибкой;
- старые записи с исходным текстом
  `XHR/fetch returned 429; no retry attempted` классифицируются так же, без
  переписывания истории.

Повторных запросов при 429 нет. Если сбор остановлен из-за 429, повторяйте
запуск после паузы, а не учащайте запросы.

### Коды возврата

| Код | Значение |
|---|---|
| `0` | Успешно, объявления извлечены |
| `2` | Блокировка, CAPTCHA, 429 основного документа или требование авторизации |
| `3` | Таймаут навигации/ожидания |
| `4` | Ошибка Playwright |
| `5` | Карточки не найдены, структура отличается |
| `7` | Видимый режим запрошен без графического дисплея |
| `130` | Прервано пользователем |

## Даты публикации

Avito отдаёт дату как относительный текст в `[data-marker="item-date"]`.
В проверенной разметке:

- у 6 из 40 карточек есть `[data-marker="item-date"]`;
- у 34 из 40 `dateInfoStep` пустой, а `datetime`, `title`, `aria-label` и
  другие атрибуты с датой отсутствуют;
- в JSON-LD найден один `validFrom=2026-11-09` для карточки `8338408929`; он
  сохранён как `date_candidates` с `confidence: low`, но не используется как
  primary `published_at`, потому что конфликтует с порядком сортировки.

Модуль сохраняет исходный текст и считает приблизительный `published_at`:

- `1 час назад` → время загрузки минус 1 час, точность `hour`;
- `1 минуту назад` → минус 1 минута, точность `minute`;
- `3 дня назад` → дата минус 3 дня, время нормализуется к 00:00 локального
  времени, точность `day`;
- `1 неделю назад` → минус 7 дней, точность `week`;
- `1 месяц назад` → минус 30 дней, точность `month`;
- `1 год назад` → минус 365 дней, точность `year`;
- `Сегодня`, `Вчера`, `Позавчера` → соответствующая дата, точность `day`;
- `12 ноября`, `12 ноября 2025`, `12.11.2025`, `2026-11-09` → абсолютная
  дата, точность `day`.

Это **не точная метка публикации**, а оценка по отображаемому тексту. Если
дата не распознана, `published_at` остаётся `null`; исходный текст и
кандидаты сохраняются.

### Дата публикации: только поисковая выдача

Сборщик не открывает страницы объявлений ради даты. `published_at`
извлекается только из карточки поисковой выдачи; если даты там нет,
`published_at` остаётся `null`. Дополнительных HTTP-запросов на объявление
не выполняется.

Точность фиксируется в `published_at_precision` (`day`, `hour`, `minute`,
`week`, `month`, `year`), источник — в `published_at_source`
(`item-date`, `json_ld.validFrom`). В Web UI приблизительная дата помечается
символом `~`; точная дата из старой записи (`item-detail`) выводится без
пометки.

Если точное время всё же нужно исправить вручную, используйте CLI (это
операция над базой, без запросов к Avito):

```powershell
python avito_db.py --db avito_hunter.db set-published-at `
  --avito-id 8504730810 `
  --value "2026-12-03T15:40:00+05:00" `
  --text "вчера в 15:40"
```

После этого `published_at_precision='minute'`, и Web UI показывает время.
Повторные сканирования с относительной датой не затирают точное значение:
`prefer_published_at()` и триггер `protect_published_at` сохраняют более
точную запись.

### Если карточка показывает старую дату

Avito может показывать в поисковой карточке исходную дату («7 дней назад»),
хотя объявление поднято сегодня. В JSON-LD при этом есть более свежий
`validFrom`. Если JSON-LD-дата новее даты из карточки минимум на 2 дня,
сборщик использует её как primary с точностью `day` и
`published_at_source='json_ld.validFrom'` (confidence `low`).

### Проверка сортировки по датам

`date_verification` содержит:

- `status`: `verified`, `partially_verified`, `violations_found` или
  `insufficient_data`;
- `dated_cards` — карточки с primary-датой;
- `without_primary_date` — карточки без primary-даты;
- `comparable_pairs` — сколько соседних пар удалось сравнить;
- `violations` — найденные нарушения порядка;
- `coverage` — доля карточек с primary-датой;
- `low_confidence_candidates` — кандидаты, исключённые из проверки.

В текущем запуске: `partially_verified`, `dated_cards=6`,
`comparable_pairs=5`, `violations=0`. `date_order_ok` равен `null`, потому что
дат недостаточно для полноценной проверки; `true` выставляется только при
статусе `verified`.

## Счётчик объявлений

В текущем запуске:

- `<title>`: 40 объявлений;
- `[data-marker="page-title/count"]`: 1;
- `[data-marker="item"]` в DOM: 40.

Модуль использует число из `<title>` как primary `title_count`
(`title_count_source=document_title`), а `page-title/count` сохраняет
отдельно:

- `title_count_element_count`;
- `title_count_element_text`;
- `title_count_element_value`.

Поэтому `count_mismatch` считается как `40 - 40 = 0`, а не как `1 - 40 = -39`.
Несогласованный элемент `page-title/count=1` фиксируется в
`count_mismatch_note` и аудите, но не создаёт ложного вывода о потерянных
объявлениях.

Исторический случай 43/39: в сохранённой странице `page-title/count` был 43,
а DOM — 39; видимых 39, скрытых 0, следующей страницы нет, прокрутка не
добавляла карточки. Это не ленивая загрузка; серверный счётчик и отрисованный
DOM могут расходиться.

## География

В текущем запуске:

- URL path: `/ufa/`;
- селектор региона: `Уфа, район, радиус`;
- `location_id`: `646600` (из `slocation` в ссылке карточки);
- `scope`: `regional`;
- `federal_coverage_confirmed`: `false`.

Объявления из Белгорода, Калуги, Санкт-Петербурга и других городов появляются
потому, что они доступны с доставкой в выбранный регион Уфа. Это **не**
подтверждает федеральный охват: выбран именно регион Уфа, а не «Все регионы».

## Статистика

Для каждой страницы и для всего запуска сохраняются:

- номер страницы;
- URL страницы;
- `cards_in_dom` — количество карточек в DOM;
- `visible_cards` / `hidden_cards` — видимые и скрытые карточки;
- `title_count` — число из `<title>` (`document_title`);
- `title_count_source` — `document_title` или `page-title/count`;
- `title_count_element_count` / `title_count_element_text` /
  `title_count_element_value` — отдельная статистика элемента
  `page-title/count`;
- `count_mismatch` — разница между primary `title_count` и DOM;
- `records` — количество записей до дедупликации;
- `extracted` — записи с `id`, `title`, `price`, `link`;
- `complete` — записи с `id`, `title`, `price`, `location`, `link`,
  `description`;
- `skipped` и `skipped_details` — карточки без обязательных полей и причины;
- `duplicates` и `duplicate_ids` — дубли, удалённые по ID;
- `with_published_at` — количество primary-дат;
- `with_date_candidate` — количество записей с любым кандидатом даты;
- `without_any_date` — количество записей без даты и кандидатов;
- `date_sources` — `item_date`, `json_ld_validFrom`, `none`;
- `date_verification` — статус, покрытие, сравнимые пары и нарушения;
- `newest_date_text` / `oldest_date_text` — крайние primary-даты;
- `date_order_ok` — `true` только при `verified`, `false` при нарушениях,
  `null` при частичной проверке;
- `http_status`, `initial_http_status`, `document_statuses`;
- `document_responses` / `api_responses` — статус, URL, тип ресурса и
  `received_at`;
- `http_429_observed` и `audit.http_429` — отдельная фиксация 429;
- `errors` — таймауты, отсутствие карточек, 429 и другие причины.

## Результаты и диагностические артефакты

| Путь | Содержимое |
|---|---|
| `results/announcements.json` | уникальные объявления и общая статистика |
| `results/page_1.json` | URL, HTTP-статусы, статистика, ошибки, записи страницы |
| `results/report.json` | общая статистика без массива объявлений |
| `results/page_1.html`, `results/page_1.png` | сохранённая страница |
| `results/page.html`, `results/page.png` | копия для обратной совместимости |
| `results/diagnostics/` | HTML/PNG при ошибках, таймаутах и блокировках |
| `results/manual_state.json` | состояние ручного вмешательства |

`results/` и `results/diagnostics/` исключены из Git через `.gitignore`.
Каталог диагностики можно изменить через `--diagnostics-dir`.

## Прокси

Сборщик получает `--proxy-index` — индекс записи в `proxy_list_text`. Он
читает список из SQLite, проверяет запись и передаёт её в
`browser.new_context(proxy=...)`:

```python
{
    "server": "socks5://host:1080",
    "username": "user",   # если есть
    "password": "pass",   # если есть
}
```

Поддерживаются `http://`, `https://`, `socks5://`, авторизация и прямое
подключение (без `--proxy-index`). Прокси применяется ко всему трафику
браузерного контекста, включая XHR/fetch.

Сборщик **не переключает** прокси сам: он использует ровно один индекс.
Перебор и выбор следующего прокси выполняет `Scheduler` через
`proxy_manager.build_attempts()`.

При ошибке прокси/транспорта сборщик возвращает код `8`:

- `net::ERR_PROXY_CONNECTION_FAILED`;
- `net::ERR_TUNNEL_CONNECTION_FAILED`;
- `net::ERR_PROXY_AUTH_UNSUPPORTED`;
- `net::ERR_SOCKS_CONNECTION_FAILED`;
- `net::ERR_CONNECTION_RESET` / `CLOSED` / `REFUSED`;
- `net::ERR_NAME_NOT_RESOLVED`;
- `net::ERR_TIMED_OUT`.

Ошибки Avito (403/429/CAPTCHA) остаются кодом `2`; планировщик может
переключить прокси согласно выбранной политике NET-1. Пароли и логины не
попадают в `scan_history`, `scheduler.log` и Telegram: ошибки проходят через
`proxy_manager.sanitize_proxy_text()`.

## Super-Debug (DBG-1)

Расширенная диагностика браузера для сравнения окружений (Windows, Linux,
Docker AMD64/ARM64). Включается в «Настройки» → «Экспериментальные» →
«Super-Debug — расширенная диагностика браузера» (`browser_super_debug_enabled`,
по умолчанию выключено). Настройка сохраняется в базе и применяется ко всем
запускам collector — плановым и ручным.

Что записывается в лог collector (`scheduler_collector.log`,
`docker compose logs`):

- окружение: ОС, архитектура, Python, Playwright, Chromium, путь к браузеру,
  headless/headed, User-Agent, viewport, locale, timezone, прокси (без
  учётных данных);
- ресурсы: URL, тип, HTTP-статус, длительность, размер, результат; ошибки
  загрузки — отдельно и без ограничения;
- JavaScript: каждый загруженный скрипт, включая динамически добавленные;
- сеть: запросы, ответы, `requestfailed`, отмены и перенаправления;
- консоль: `console.error`/`warning` — всегда, `log`/`info`/`debug` — в режиме
  Super-Debug;
- исключения страницы (`pageerror`) со stack trace;
- жизненный цикл: создание страницы, навигация, DOMContentLoaded, load,
  снимки после навигации, ожидания карточек, проверки блокировки и извлечения;
- `block_kind`: `http_403`, `http_429`, `captcha`, `timeout`, `dns_error`,
  `network_error`, `js_error`, `no_cards`, `unknown`.

Снимок страницы (`super_debug snapshot`) содержит URL, title, `readyState`,
количество карточек, скриптов, запросов и ошибок. Итоговый JSON пишется в
`results/diagnostics/super_debug_<run_id>.json` (ограничен по размеру).

Фильтрация по запуску: все строки содержат `[run=<run_id>]`, поэтому
`grep 'run=a81f92c1' scheduler_collector.log` показывает только этот запуск.

Ограничения объёма: ресурсы — до 400 записей на запуск, консоль — до 200,
тексты обрезаются до 500 символов; остальное агрегируется в `super_debug
summary`. Ротация логов — общая (`log_max_bytes`, `log_backup_count`).

Безопасность: cookies, заголовки, тела запросов и ответов не пишутся;
`user:password@` удаляется из URL, секретные query-параметры (`token`, `key`,
`password`, `session` и т.п.) маскируются как `REDACTED`.

Super-Debug не меняет навигацию, User-Agent, прокси и извлечение карточек и не
является средством обхода защиты.

### Навигации и состояния страницы (DBG-2)

В `super_debug_<run_id>.json` добавлены разделы:

- `environment` — ОС, архитектура, Python, Playwright, Chromium, путь к
  браузеру, headless/headed, User-Agent, viewport, locale, timezone,
  `proxy_index` (без адреса и учётных данных);
- `network_events` — все запросы и ответы: `seq`, URL, метод, тип, frame,
  `is_main_document`, время, статус, длительность, `redirected_from`,
  `initiator` (из CDP, если доступен); при переполнении сохраняются первые и
  последние события, а `dropped` показывает, сколько отброшено;
- `subframe_documents` — документы вложенных фреймов; они не увеличивают
  `main_navigation_count`;
- `websockets` — URL, время открытия/закрытия и количество кадров без
  содержимого;
- `cdp` — `available`, `error` и события `Network.requestWillBeSent`
  (initiator), `Page.frameNavigated` (type), `Page.navigatedWithinDocument`;
- `navigation_summary` — `initial_http_status`, `final_http_status`,
  `main_navigation_count`, `redirect_count`, `final_url`, `transition_kind`,
  `document_statuses`, `same_document_navigations`, `cards_after_security`,
  `redirect_chain`, `subframe_document_count`, `cdp_available`;
- `navigation_history` — каждая навигация основного фрейма с `kind`
  (`document` или `same_document`), временем и связанным document-запросом;
- `document_responses` — все ответы основного документа: URL, метод, статус,
  время начала/завершения, длительность, `redirected_from`, номер навигации;
- `page_state_timeline` — снимки после навигации, DOMContentLoaded, load,
  появления проверки, смены title, контейнера выдачи, первой карточки,
  ожидания карточек, проверки блокировки и извлечения, плюс пассивные снимки
  во время ожидания;
- `security_checks` — заголовок, URL, элементы проверки, связанные скрипты и
  их статусы;
- `http_429_events` — каждый 429 с типом (`document`, `iframe`, `xhr`,
  `fetch`, `other`), frame и признаком основного документа.

Счётчики в `summary`: `requests` — зарегистрированные запросы, `responses` —
полученные ответы, `request_failed` — запросы с ошибкой, `in_flight` —
запросы без завершённого события на момент снимка, `resources` — завершённые
записи ресурсов (`responses + request_failed`). `by_type` считает все
ресурсы, включая iframe и редирект-хопы, поэтому может быть больше
`document_responses`, где только основной документ.

### Browser fingerprint (DBG-2A)

Раздел `browser_fingerprint` собирается один раз за запуск, после первой
навигации, и содержит:

- `navigator` — userAgent, platform, userAgentData (Client Hints), language,
  languages, webdriver, hardwareConcurrency, deviceMemory, maxTouchPoints,
  cookieEnabled, onLine, vendor, product, productSub, doNotTrack;
- `screen` — размеры, avail*, colorDepth, pixelDepth, inner/outer, DPR,
  orientation, visibilityState;
- `locale` — locale, timeZone, calendar, numberingSystem;
- `hardware` — hardwareConcurrency, deviceMemory, `navigator.connection`;
- `webgl` — available, webgl2, vendor, renderer, version, GLSL, расширения,
  MAX_TEXTURE_SIZE, MAX_RENDERBUFFER_SIZE, debug vendor/renderer;
- `canvas` — доступность API и измерение на отдельном canvas (только хэш);
- `audio` — AudioContext/OfflineAudioContext и измерение (только контрольная
  сумма, без аудиоданных);
- `fonts` — Font Loading API, `document.fonts`, небольшой фиксированный набор
  обнаруженных шрифтов;
- `api_capabilities` — WebAssembly, Web Workers, Service Workers, IndexedDB,
  localStorage, sessionStorage, WebSocket, WebRTC (`available`/`unavailable`/
  `error`);
- `http_headers` — только безопасный набор (Accept, Accept-Language,
  Accept-Encoding, Sec-CH-UA*, Sec-Fetch-*); cookies и Authorization не
  копируются;
- `network` — protocol, remote IP/port, cache/service worker из CDP;
- `tls` — protocol, cipher, key exchange, issuer, validity из CDP
  `securityDetails`;
- `tls_fingerprint` — `unsupported`: Playwright/CDP не отдаёт ClientHello,
  JA3/JA4 не вычисляется;
- `tcp` — `unsupported`: MSS, window scale и TCP options недоступны без
  packet capture.

Служебные поля: `collected_at`, `collection_stage`, `measurement_method`,
`collection_errors`. В `environment` добавлены `launch_args`, `gpu`,
`process_arch` и `system_libraries` (последнее — `unsupported`).

Значения не подменяются и не нормализуются; недоступные API помечаются
`null`/`unsupported` с причиной. Дополнительных запросов к Avito не
выполняется.

`transition_kind` принимает значения `document_navigation`, `http_redirect`,
`history_api`, `js_rendered`, `dom_update`, `unknown`. HTTP 439 не считается
блокировкой: классификация учитывает итоговый статус, содержимое страницы и
наличие карточек. 429 основного документа без выдачи — ошибка сбора; 429
вспомогательного XHR/fetch при загруженной выдаче — предупреждение.

Наблюдение пассивное: скрипты в страницу не внедряются, состояние снимается
через `page.evaluate` в ключевых точках и с интервалом 500 мс во время
ожидания (не более 40 снимков).

## Browser extensions (BEXT-1/2/4)

`browser_extensions.py` — единый реестр дополнительных компонентов Playwright.
`browser_extension_manager.py` — каталог GitHub, подпись, SHA-256, ZIP,
установка и версии. Коллектор не скачивает и не распаковывает пакеты: он
загружает только уже установленные, проверенные и включённые модули из
`<data-dir>/extensions/installed`.

Точка подключения — `public_search_probe.main()` после `context.new_page()` и
`page.set_default_timeout()`, до `SuperDebugSession.attach()`. Реестр получает
уже созданные Browser, BrowserContext, Page и logger. Он не создаёт браузер
заново и не меняет `browser_launch_kwargs()`/`browser_context_kwargs()`,
User-Agent, прокси, headless/visible режим, таймауты и `storage_state`.

Установка и включение выполняются через UI/API менеджера. Установка не
включает расширение автоматически; включение применяется при следующем
запуске коллектора. Ошибка загрузки одного расширения не останавливает сбор.

При включённом Super-Debug раздел `browser_extensions` содержит `registry`,
`installed`, `enabled`, `initialization`, `compatibility`, `errors`,
`versions` и безопасные `details`. Токены, пароли, API-ключи и credentials
прокси вырезаются. Если установленный компонент не прошёл проверку подписи
или целостности файлов, он не загружается, а причина попадает в
`browser_extensions.load_errors`; сбор при этом продолжается.

Интеграционный тест BEXT-3 использует тестовый компонент
`test.local_page_probe` и локальную HTML-страницу
`tests/fixtures/browser_extension_page.html`. Компонент читает заголовок,
DOM и JavaScript-маркер, не меняя навигацию и параметры браузера.

## Ограничения

- Одна страница за запуск; пагинация не используется.
- Нет параллельного сбора: планировщик выполняет поиски последовательно.
- Нет stealth-плагинов, подмены User-Agent/Canvas/WebGL, прокси и
  CAPTCHA-solving.
- Модуль не авторизуется и не открывает скрытые разделы.
- Селекторы привязаны к разметке Avito на дату проверки.
- `published_at` для относительных дат — приблизительная оценка.
- Видимая дата есть не у всех карточек; для остальных `published_at=null`.
- `reserved` и `delivery_avito` — найденные DOM-признаки, а не гарантия
  фактического состояния товара.
- `is_reserved = NULL` и `shipping_available = NULL` остаются `NULL` в SQLite;
  для отображения считаются `false`.
- `ready_to_ship` в текущей разметке не обнаружен: значение `NULL`, а не
  `false`.
- `shipping_text` может быть `NULL`, если доставка подтверждена только иконкой
  без текстовой надписи.
- При 429 основного документа сбор останавливается; XHR 429 фиксируется без
  повторных запросов.

## Связанные документы

- [ARCHITECTURE.md](ARCHITECTURE.md) — процессы и планировщик.
- [EXTENSIONS.md](EXTENSIONS.md) — каталог, пакеты и публикация расширений.
- [DATABASE.md](DATABASE.md) — таблицы и импорт.
- [MAINTENANCE.md](MAINTENANCE.md) — очистка `results/`.
- [DEVELOPMENT_HISTORY.md](DEVELOPMENT_HISTORY.md) — история исследований
  разметки и старые результаты.
