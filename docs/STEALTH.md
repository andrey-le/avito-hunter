# Super-Debug 2: диагностика Playwright Stealth

Раздел `stealth` в Super-Debug JSON отвечает на вопрос «что именно делает
Stealth в этом запуске»: какая версия загружена, какие компоненты включены,
какие параметры им переданы, применились ли они и что изменилось в браузере.

Диагностика только наблюдает. Она не меняет поведение Stealth, не включает и не
выключает компоненты, не подбирает параметры и не влияет на сбор объявлений.

## Статический профиль

С версии профиля `avito-hunter-static/1.0.0` коллектор не создаёт `Stealth()`
без аргументов. Конфигурация зафиксирована в `stealth_profile.py`:

- все 19 флагов и 9 параметров передаются явно, значения по умолчанию
  библиотеки не используются;
- `chrome_runtime` выключен;
- `navigator_hardware_concurrency` выключен: в 2.0.3 его скрипт не попадает в
  payload, поэтому включённый флаг создавал бы ложное впечатление применения;
- языки заданы явно: `["ru-RU", "ru"]`;
- User-Agent не переопределяется — он приходит из настройки проекта
  `--user-agent`.

Платформенные отличия ограничены значениями, которые описывают реальную
платформу:

| Параметр | Windows | Linux |
|---|---|---|
| `navigator_platform` | включён, `Win32` | выключен, нативное значение |
| `webgl_vendor` | включён, `Intel Inc.` / `Intel Iris OpenGL Engine` | включён, `Intel Inc.` / `Intel Iris OpenGL Engine` |
| `navigator_user_agent_override` | `None` | `None` |
| архитектура | не подменяется | не подменяется |

WebGL намеренно закреплён на обеих платформах. С нативным headless-WebGL
(SwiftShader) OpenWrt получает CAPTCHA даже при опросе раз в два часа; пара
Intel — осознанный выбор по результатам наблюдений, а не копирование
Windows-хоста. Платформа при этом не подменяется: на Linux
`navigator.platform` остаётся нативным.

Валидация профиля проверяет:

- установленную версию пакета (ожидается `2.0.3`);
- что все параметры сигнатуры зафиксированы, а неизвестных нет;
- что на Linux не заданы Windows-значения платформы и User-Agent;
- что у включённых компонентов скрипт действительно попал в payload.

Результат валидации виден в Super-Debug: `stealth.profile.validation`.

## Как включить и запустить

1. Включите Super-Debug: «Настройки» → «Экспериментальные» → «Super-Debug»
   (или запустите коллектор с `--super-debug`).
2. Запустите сбор обычным способом — из планировщика или вручную.
3. Откройте файл:

```
results/diagnostics/super_debug_<run_id>.json
```

Разделы `stealth` и `stealth_verification` находятся на верхнем уровне рядом с
`environment` и `browser_fingerprint`.

Ручной запуск для проверки:

```bash
python public_search_probe.py --super-debug --db-path avito_hunter.db \
  --results-dir results --diagnostics-dir results/diagnostics \
  --timeout-ms 20000 --wait-ms 1000 "<URL поисковой выдачи>"
```

## Структура `stealth`

| Поле | Смысл |
|---|---|
| `available` | пакет найден и импортирован |
| `enabled` | диагностика включена в этом запуске |
| `profile` | статический профиль: id, версия, платформа, архитектура, компоненты, параметры, валидация |
| `package_name`, `package_version` | имя и версия установленного пакета |
| `package_path`, `module_path` | каталог пакета и путь к `__init__.py` |
| `distribution_name`, `distribution_version` | метаданные `importlib.metadata` |
| `python_version`, `python_executable` | интерпретатор, которым запущен сбор |
| `package_hash` | SHA-256 по всем `.py` и `.js` файлам пакета |
| `package_files` | путь, размер и SHA-256 каждого файла (до 40) |
| `integration_mode` | как библиотека подключена |
| `initialization_status` | `not_installed` / `disabled` / `initialized` / `partially_initialized` / `failed` / `unknown` |
| `initialization_error` | текст ошибки инициализации, если была |
| `payload` | SHA-256 и размер итогового init script, разобранные `opts` |
| `components` | все параметры конструктора с фактическими значениями |
| `scripts` | все JS-скрипты пакета: имя, размер, SHA-256, попал ли в payload |
| `observed.cli_args` | аргументы Chromium после патча Stealth (прокси замаскирован) |
| `observed.context_kwargs` | `user_agent` и `sec-ch-ua`, реально переданные в context |
| `lifecycle` | этапы запуска с временем и статусом |
| `registered_scripts` | какие init scripts и к какому объекту применены |
| `errors` | ошибки импорта, создания, регистрации и исполнения |

### Компоненты

`components` строится из `inspect.signature(Stealth.__init__)` установленной
версии, а не из документации. Для каждого элемента:

- `kind` — `flag` (включатель) или `parameter` (значение);
- `enabled` — фактическое значение флага;
- `default_enabled` — значение по умолчанию из сигнатуры;
- `parameters.value` — фактическое значение;
- `parameter_sources.value` — `default`, `constructor_argument` или
  `library_derived`;
- `script` — какой JS-файл отвечает за компонент;
- `applied` — попал ли этот скрипт в итоговый payload;
- `script_in_payload` — то же, что `applied`, но названо явно;
- `registered` — init script с этим компонентом зарегистрирован на контексте;
- `verified` — проверка компонента дала `matches`/`consistent`;
- `initialization_status` — `applied`, `disabled`, `not_applied`,
  `not_applicable` или `unknown`;
- `applied_via` — `init_script`, `cli_arg`, `context_kwarg`, `http_header`.

Четыре состояния намеренно разделены: компонент **доступен** (есть в API),
**включён** (`enabled`), **применён** (`applied`/`script_in_payload`),
**зарегистрирован** (`registered`) и **подтверждён** (`verified`).

### Lifecycle

Этапы: `stealth_instance_created`, `playwright_prepare`, `playwright_started`,
`browser_launched`, `stealth_applied`, `context_created`, `page_created`,
`first_navigation`, `fingerprint_collected`. У каждого — `at`, `elapsed_ms`,
`status` и дополнительные поля.

## Структура `stealth_verification`

Сопоставляет включённые компоненты с измеренными свойствами браузера.

```json
{
  "status": "partially_verified",
  "checks": [
    {
      "component": "navigator_platform",
      "property": "navigator.platform",
      "expected": "Win32",
      "observed": "Win32",
      "result": "matches",
      "note": ""
    }
  ],
  "observations": {"before": {...}, "after": {...}}
}
```

Результаты проверки: `matches` (совпало с заявленным параметром),
`consistent` (согласуется с включённым компонентом), `inconsistent`
(противоречит), `not_applied` (компонент включён, но скрипт не в payload),
`not_verifiable` (наблюдаемого свойства нет).

`status` — `verified`, `partially_verified`, `not_verifiable` или `disabled`.
Одно значение вроде `navigator.webdriver = false` не считается доказательством
успеха: каждый компонент проверяется отдельно, а расхождения показываются как
наблюдения.

### Про «до и после»

`observations.before` снимается сразу после создания страницы, но init script
Stealth уже активен на `about:blank` — это не состояние «до Stealth». В самом
поле стоит пояснение. Настоящий baseline потребовал бы второго контекста без
Stealth, а это изменило бы поведение браузера, поэтому он не собирается.

## Что показала установленная версия 2.0.3

- 28 параметров конструктора: 19 флагов и 9 значений.
- 20 JS-скриптов; по умолчанию в payload попадают 18.
- `chrome_runtime` по умолчанию выключен.
- `navigator_hardware_concurrency` принимается, но его скрипт **не попадает** в
  `_evasion_scripts`, поэтому компонент не применяется; сам скрипт к тому же
  жёстко возвращает 4.
- `sec_ch_ua` применяется HTTP-заголовком, а не скриптом.
- `navigator_webdriver` и `navigator_languages` дополнительно патчат аргументы
  Chromium (`--disable-blink-features=AutomationControlled`,
  `--accept-lang=...`).
- `navigator_user_agent` подменяет `user_agent` контекста.
- При `context.new_page()` init script регистрируется на контексте; страница
  наследует его, отдельной регистрации на странице нет.

## Ограничения

- Playwright не отдаёт список зарегистрированных init scripts. `registered_scripts`
  строится по факту вызова `apply_stealth_sync` и хешу payload, а не по
  внутреннему реестру браузера.
- Содержимое сторонних скриптов не сохраняется — только имя, размер и SHA-256.
- `userAgentData` доступен только в secure context; на `data:`/`about:blank`
  проверка помечается `not_verifiable`.
- Прокси-креденшелы и заголовки авторизации в JSON не попадают: аргументы с
  `proxy` маскируются, из context kwargs сохраняются только `user_agent` и
  `sec-ch-ua`.
