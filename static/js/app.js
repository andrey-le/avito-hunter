const page = window.ACTIVE_PAGE || "dashboard";
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function fmt(value) {
  if (value === null || value === undefined || value === "") return "—";
  return escapeHtml(value);
}

function fmtDate(value) {
  if (!value) return "—";
  const text = String(value);
  // The server already converted the timestamp to the configured timezone.
  // Only format it here; never convert it a second time in the browser.
  const match = text.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})/);
  if (match) return escapeHtml(`${match[1]} ${match[2]}`);
  return escapeHtml(text);
}

function avitoUrl(url) {
  if (!url) return "";
  return String(url).startsWith("/") ? `https://www.avito.ru${url}` : String(url);
}

function avitoLink(url, label = "Открыть на Avito") {
  const value = String(url ?? "").trim();
  if (!/^https?:\/\//i.test(value)) return "";
  return `<a class="avito-link" href="${escapeHtml(value)}" target="_blank" rel="noopener noreferrer" title="Открыть объявление на Avito в новой вкладке">${escapeHtml(label)}</a>`;
}

function eventMeta(parts) {
  return parts.filter(Boolean).join(" · ");
}

function triBadge(value, trueText = "да", falseText = "нет") {
  if (value === true || value === 1) return `<span class="badge ok">${trueText}</span>`;
  if (value === false || value === 0) return `<span class="badge danger">${falseText}</span>`;
  return `<span class="badge unknown">неизвестно</span>`;
}

function listingStatus(status) {
  const value = status || {
    color: "gray",
    label: "Неизвестно",
    description: "Недостаточно данных для определения статуса",
  };
  const color = ["red", "yellow", "green", "gray"].includes(value.color)
    ? value.color
    : "gray";
  const label = value.label || "Неизвестно";
  const description =
    value.description || "Недостаточно данных для определения статуса";
  return `<span class="listing-status ${color}" title="${escapeHtml(description)}" aria-label="${escapeHtml(description)}"><span class="dot"></span><span class="status-text">${escapeHtml(label)}</span></span>`;
}

function telegramStatusBadge(status) {
  const classes = {
    pending: "warn",
    sending: "warn",
    sent: "ok",
    failed: "danger",
  };
  const cls = classes[status] || "unknown";
  return `<span class="badge ${cls}">${escapeHtml(status || "unknown")}</span>`;
}

function historyObject(item) {
  const payload = item.payload || {};
  return payload.title || payload.search_name || payload.avito_id || "—";
}

function historyPreview(text, limit = 90) {
  const compact = String(text || "").replace(/\s+/g, " ").trim();
  if (!compact) return "—";
  return compact.length > limit ? `${compact.slice(0, limit)}…` : compact;
}

function toast(message, isError = false) {
  const el = $("#toast");
  if (!el) return;
  el.textContent = message;
  el.className = `toast${isError ? " error" : ""}`;
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.add("hidden"), 4000);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      detail = body.detail || detail;
    } catch (_) {}
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return response.json();
}

function statCard(label, value) {
  return `<div class="stat"><div class="label">${escapeHtml(label)}</div><div class="value">${escapeHtml(value)}</div></div>`;
}

function eventItem(title, meta) {
  return `<div class="event"><div>${title}</div><div class="meta">${meta}</div></div>`;
}

async function loadDashboard() {
  const data = await api("/api/stats");
  const s = data.stats;
  $("#stats-grid").innerHTML = [
    statCard("Всего объявлений", s.total_listings),
    statCard("Активных", s.active_listings),
    statCard("Зарезервировано", s.reserved),
    statCard("Неизвестный резерв", s.unknown_reservation),
    statCard("Новых за 24ч", s.new_24h),
    statCard("Поисков", s.search_queries),
    statCard("Включённых поисков", s.enabled_searches),
    statCard("В нескольких поисках", s.multi_search),
  ].join("");

  const e = data.events;
  $("#events-new").innerHTML = e.new_listings.length
    ? e.new_listings.map((x) => eventItem(
        `${listingStatus(x.status)} <a href="/listings/${encodeURIComponent(x.avito_id)}">${fmt(x.title)}</a> — ${fmt(x.price)} ₽`,
        eventMeta([fmt(x.location), fmtDate(x.first_seen_at), avitoLink(x.url)])
      )).join("")
    : `<p class="muted">Нет данных</p>`;
  $("#events-prices").innerHTML = e.price_changes.length
    ? e.price_changes.map((x) => eventItem(
        `${listingStatus(x.status)} ${fmt(x.title)} — ${fmt(x.price)} ₽`,
        eventMeta([fmtDate(x.observed_at), avitoLink(x.url)])
      )).join("")
    : `<p class="muted">Нет данных</p>`;
  $("#events-reservations").innerHTML = e.reservation_changes.length
    ? e.reservation_changes.map((x) => eventItem(
        `${listingStatus(x.status)} ${fmt(x.title)}: ${fmt(x.old_value)} → ${fmt(x.new_value)}`,
        `${fmtDate(x.observed_at)} · ${fmt(x.source_text)}`
      )).join("")
    : `<p class="muted">Нет данных</p>`;
  $("#events-errors").innerHTML = e.errors.length
    ? e.errors.map((x) => eventItem(
        `Запуск #${x.id}: ${fmt(x.status)}`,
        `${fmtDate(x.started_at)} · ${fmt(x.errors)}`
      )).join("")
    : `<p class="muted">Ошибок нет</p>`;
  $("#events-scans").innerHTML = e.completed_scans.length
    ? e.completed_scans.map((x) => eventItem(
        `Запуск #${x.id}: ${fmt(x.status)}`,
        `${fmtDate(x.started_at)} · карточек ${fmt(x.cards_found)} · новых ${fmt(x.new_listings)}`
      )).join("")
    : `<p class="muted">Нет данных</p>`;
}

let searchesCache = [];

async function loadSearches() {
  searchesCache = await api("/api/searches");
  const tbody = $("#searches-table");
  if (tbody) {
    tbody.innerHTML = searchesCache.map((s) => `
      <tr>
        <td>${s.id}</td>
        <td>${fmt(s.name)}</td>
        <td class="url-cell">${s.url ? `<a href="${escapeHtml(avitoUrl(s.url))}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(s.url)}">${fmt(s.url)}</a>` : "—"}</td>
        <td>${s.interval_minutes}</td>
        <td>${s.enabled ? '<span class="badge ok">вкл</span>' : '<span class="badge unknown">выкл</span>'}</td>
        <td>${fmtDate(s.last_run_at)}</td>
        <td>${fmtDate(s.next_run_at)}</td>
        <td>${fmt(s.last_status)}</td>
        <td>${fmt(s.last_error)}</td>
        <td class="actions">
          <button class="btn small secondary" data-action="edit" data-id="${s.id}">Изменить</button>
          <button class="btn small secondary" data-action="toggle" data-id="${s.id}">${s.enabled ? "Отключить" : "Включить"}</button>
          <button class="btn small" data-action="run" data-id="${s.id}">Запустить</button>
          <button class="btn small danger" data-action="delete" data-id="${s.id}">Удалить</button>
        </td>
      </tr>
    `).join("") || `<tr><td colspan="10" class="muted">Поисков нет</td></tr>`;
  }
  populateSearchSelects();
}

function populateSearchSelects() {
  for (const id of ["filter-search", "scan-search"]) {
    const select = document.getElementById(id);
    if (!select) continue;
    const current = select.value;
    select.innerHTML = `<option value="">Все</option>` + searchesCache.map(
      (s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`
    ).join("");
    select.value = current;
  }
}

function openSearchModal(search = null) {
  $("#search-modal").classList.remove("hidden");
  $("#search-modal-title").textContent = search ? "Изменить поиск" : "Добавить поиск";
  $("#search-id").value = search ? search.id : "";
  $("#search-name").value = search ? search.name : "";
  $("#search-url").value = search ? search.url : "";
  $("#search-interval").value = search ? search.interval_minutes : 60;
  $("#search-enabled").checked = search ? Boolean(search.enabled) : true;
}

function closeSearchModal() {
  $("#search-modal").classList.add("hidden");
}

async function submitSearchForm(event) {
  event.preventDefault();
  const id = $("#search-id").value;
  const payload = {
    name: $("#search-name").value.trim(),
    url: $("#search-url").value.trim(),
    interval_minutes: Number($("#search-interval").value),
    enabled: $("#search-enabled").checked,
  };
  try {
    if (id) {
      await api(`/api/searches/${id}`, { method: "PUT", body: JSON.stringify(payload) });
    } else {
      await api("/api/searches", { method: "POST", body: JSON.stringify(payload) });
    }
    closeSearchModal();
    await loadSearches();
    toast("Поиск сохранён");
  } catch (error) {
    toast(error.message, true);
  }
}

async function handleSearchAction(event) {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const id = Number(button.dataset.id);
  const action = button.dataset.action;
  const search = searchesCache.find((s) => s.id === id);
  if (!search) return;
  try {
    if (action === "edit") {
      openSearchModal(search);
    } else if (action === "toggle") {
      await api(`/api/searches/${id}/${search.enabled ? "disable" : "enable"}`, { method: "POST" });
      await loadSearches();
      toast(search.enabled ? "Поиск отключён" : "Поиск включён");
    } else if (action === "run") {
      const result = await api(`/api/searches/${id}/run`, { method: "POST" });
      const messages = {
        queued: "Поиск поставлен в очередь",
        already_queued: "Поиск уже ожидает в очереди",
        started: "Запуск планировщика начат",
      };
      toast(messages[result.status] || result.status);
    } else if (action === "delete") {
      if (!confirm(`Удалить поиск «${search.name}»? Объявления и история сохранятся, будут удалены только связи.`)) return;
      await api(`/api/searches/${id}`, { method: "DELETE" });
      await loadSearches();
      toast("Поиск удалён");
    }
  } catch (error) {
    toast(error.message, true);
  }
}

let listingPage = 1;

async function loadListings(pageNumber = 1) {
  listingPage = pageNumber;
  const params = new URLSearchParams();
  const searchId = $("#filter-search")?.value;
  if (searchId) params.set("search_id", searchId);
  const priceMin = $("#filter-price-min")?.value;
  if (priceMin) params.set("price_min", priceMin);
  const priceMax = $("#filter-price-max")?.value;
  if (priceMax) params.set("price_max", priceMax);
  const location = $("#filter-location")?.value.trim();
  if (location) params.set("location", location);
  for (const [id, key] of [["filter-reserved", "reserved"], ["filter-shipping", "shipping"], ["filter-ready", "ready"]]) {
    const value = document.getElementById(id)?.value;
    if (value) params.set(key, value);
  }
  if ($("#filter-new")?.checked) params.set("new_only", "true");
  if ($("#filter-price-changed")?.checked) params.set("price_changed", "true");
  params.set("sort", $("#filter-sort")?.value || "first_seen_desc");
  params.set("page", pageNumber);
  params.set("page_size", "25");

  const data = await api(`/api/listings?${params.toString()}`);
  $("#listings-table").innerHTML = data.items.map((x) => `
    <tr>
      <td><a href="/listings/${encodeURIComponent(x.avito_id)}">${fmt(x.title)}</a></td>
      <td>${fmt(x.price)}</td>
      <td>${fmt(x.location)}</td>
      <td>${fmtDate(x.published_at)}</td>
      <td>${fmtDate(x.first_seen_at)}</td>
      <td>${fmtDate(x.last_seen_at)}</td>
      <td>${listingStatus(x.status)}</td>
      <td>${triBadge(x.ready_to_ship)}</td>
      <td>${fmt(x.search_names)}</td>
      <td><a href="${escapeHtml(avitoUrl(x.url))}" target="_blank" rel="noopener">Avito</a></td>
    </tr>
  `).join("") || `<tr><td colspan="10" class="muted">Нет объявлений</td></tr>`;
  renderPagination("#listings-pagination", data, loadListings);
}

function renderPagination(selector, data, loader) {
  const el = document.querySelector(selector);
  if (!el) return;
  el.innerHTML = `
    <button class="btn secondary" ${data.page <= 1 ? "disabled" : ""} data-page="${data.page - 1}">←</button>
    <span>Страница ${data.page} из ${data.pages || 1} · всего ${data.total}</span>
    <button class="btn secondary" ${data.page >= data.pages ? "disabled" : ""} data-page="${data.page + 1}">→</button>
  `;
  el.querySelectorAll("button[data-page]").forEach((button) => {
    button.addEventListener("click", () => loader(Number(button.dataset.page)));
  });
}

async function loadListingDetail() {
  const root = $("#listing-detail");
  if (!root) return;
  const id = root.dataset.avitoId;
  try {
    const data = await api(`/api/listings/${encodeURIComponent(id)}`);
    const l = data.listing;
    root.innerHTML = `
      <div class="panel">
        <h2>${fmt(l.title)}</h2>
        <div class="detail-grid">
          <div class="item"><div class="label">Статус</div>${listingStatus(l.status)}<div class="muted">${escapeHtml(l.status?.description || "")}</div></div>
          <div class="item"><div class="label">Цена</div>${fmt(l.price)}</div>
          <div class="item"><div class="label">Город</div>${fmt(l.location)}</div>
          <div class="item"><div class="label">Публикация</div>${fmtDate(l.published_at)} (${fmt(l.published_at_precision)})</div>
          <div class="item"><div class="label">Источник даты</div>${fmt(l.published_at_source)} / ${fmt(l.published_at_confidence)}</div>
          <div class="item"><div class="label">Первое обнаружение</div>${fmtDate(l.first_seen_at)}</div>
          <div class="item"><div class="label">Последнее обнаружение</div>${fmtDate(l.last_seen_at)}</div>
          <div class="item"><div class="label">Резерв</div>${triBadge(l.is_reserved, "зарезервировано", "нет")}</div>
          <div class="item"><div class="label">Доставка</div>${triBadge(l.shipping_available)}</div>
          <div class="item"><div class="label">Готов к отправке</div>${triBadge(l.ready_to_ship)}</div>
          <div class="item"><div class="label">Ссылка</div><a href="${escapeHtml(avitoUrl(l.url))}" target="_blank" rel="noopener">Открыть Avito</a></div>
        </div>
        <p class="muted">Поиски: ${fmt(l.search_names)}</p>
      </div>
      <div class="grid-2">
        <div class="panel"><h2>История цен</h2>${renderHistoryTable(data.price_history, ["observed_at", "price"])}</div>
        <div class="panel"><h2>История статусов</h2>${renderHistoryTable(data.status_history, ["observed_at", "status_type", "old_value", "new_value", "source_text"])}</div>
      </div>
      <div class="panel"><h2>Поисковые запросы</h2>${renderHistoryTable(data.searches, ["search_id", "search_name", "first_found_at", "last_found_at"])}</div>
    `;
  } catch (error) {
    root.innerHTML = `<p class="muted">${escapeHtml(error.message)}</p>`;
  }
}

function renderHistoryTable(rows, columns) {
  if (!rows || !rows.length) return `<p class="muted">Нет данных</p>`;
  return `<div class="table-wrap"><table><thead><tr>${columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${columns.map((c) => `<td>${c.endsWith("_at") ? fmtDate(row[c]) : fmt(row[c])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

async function loadScheduler() {
  const data = await api("/api/scheduler/status");
  const state = data.state || {};
  $("#scheduler-status").innerHTML = [
    statCard("Работает", data.running ? "да" : "нет"),
    statCard("Состояние", data.state_status || "unknown"),
    statCard("Просрочено", data.overdue_count),
    statCard("Последняя проверка", fmtDate(state.last_check_at)),
    statCard("Текущий поиск", data.current_search ? data.current_search.name : "—"),
    statCard("Ближайший поиск", data.next_search ? data.next_search.name : "—"),
    statCard("Следующий запуск", data.next_search ? fmtDate(data.next_search.next_run_at) : "—"),
  ].join("");
  $("#scheduler-queue").innerHTML = data.queue.length
    ? data.queue.map((s) => eventItem(`${s.id} · ${fmt(s.name)}`, `next_run_at=${fmtDate(s.next_run_at)}`)).join("")
    : `<p class="muted">Очередь пуста</p>`;
  $("#scheduler-errors").innerHTML = data.last_errors.length
    ? data.last_errors.map((e) => eventItem(`Запуск #${e.id}: ${fmt(e.status)}`, fmt(e.errors))).join("")
    : `<p class="muted">Ошибок нет</p>`;
  const log = await api("/api/scheduler/log");
  $("#scheduler-log").textContent = log.lines.join("\n") || "Лог пуст";
}

let scanPage = 1;

async function loadScans(pageNumber = 1) {
  scanPage = pageNumber;
  const params = new URLSearchParams();
  const searchId = $("#scan-search")?.value;
  if (searchId) params.set("search_id", searchId);
  const status = $("#scan-status")?.value;
  if (status) params.set("status", status);
  params.set("page", pageNumber);
  params.set("page_size", "25");
  const data = await api(`/api/scans?${params.toString()}`);
  $("#scans-table").innerHTML = data.items.map((x) => `
    <tr>
      <td>${x.id}</td>
      <td>${fmtDate(x.started_at)}</td>
      <td>${fmt(x.search_name || x.search_id)}</td>
      <td>${fmt(x.status)}</td>
      <td>${fmt(x.cards_found)}</td>
      <td>${fmt(x.new_listings)}</td>
      <td>${fmt(x.updated_listings)}</td>
      <td>${fmt(x.errors)}</td>
      <td>${x.duration_seconds === null ? "—" : Number(x.duration_seconds).toFixed(1) + " с"}</td>
    </tr>
  `).join("") || `<tr><td colspan="9" class="muted">Нет запусков</td></tr>`;
  renderPagination("#scans-pagination", data, loadScans);
}

async function loadTelegram() {
  const data = await api("/api/settings/telegram");
  $("#telegram-bot-name").value = data.bot_name || "";
  $("#telegram-chat-id").value = data.chat_id || "";
  $("#telegram-token").value = "";
  $("#telegram-token").placeholder = data.token_configured ? "Сохранён (••••••••)" : "Не настроено";
  $("#telegram-status").textContent = data.token_configured ? "Токен сохранён (маскирован)" : "Не настроено";
  $("#telegram-enabled").checked = Boolean(data.enabled);
  $("#telegram-notify-new").checked = Boolean(data.notify_new);
  $("#telegram-notify-price-drop").checked = Boolean(data.notify_price_drop);
  $("#telegram-notify-reserved").checked = Boolean(data.notify_reserved);
  $("#telegram-notify-errors").checked = Boolean(data.notify_errors);
  $("#telegram-notify-429").checked = Boolean(data.notify_429);
  $("#telegram-exclude-reserved").checked = Boolean(data.exclude_reserved);
  $("#telegram-exclude-delivery").checked = Boolean(data.exclude_delivery);
  await loadTelegramStatus();
  await loadTelegramHistory();
}

async function loadTelegramStatus() {
  const data = await api("/api/telegram/status");
  const q = data.queue;
  $("#telegram-queue").innerHTML = [
    statCard("Ожидают", q.pending),
    statCard("Отправлено", q.sent),
    statCard("Ошибок", q.failed),
    statCard("Подавлено фильтрами", q.suppressed ?? 0),
    statCard("Всего", q.total),
  ].join("");
  $("#telegram-last-error").textContent = q.last_error ? `Последняя ошибка: ${q.last_error}` : "";
}

async function loadTelegramHistory() {
  const data = await api("/api/telegram/history?page_size=50");
  $("#telegram-history-table").innerHTML = data.items.map((item) => {
    const text = item.payload?.text || "";
    const objectName = historyObject(item);
    const preview = historyPreview(text);
    const sentMeta = item.telegram_message_id
      ? `<div class="history-sent-meta">msg #${escapeHtml(item.telegram_message_id)}</div>`
      : "";
    return `
      <tr>
        <td>${item.id}</td>
        <td>${fmtDate(item.created_at)}</td>
        <td>${fmt(item.event_type)}</td>
        <td class="cell-ellipsis" title="${escapeHtml(objectName)}">${fmt(objectName)}</td>
        <td>${telegramStatusBadge(item.status)}</td>
        <td>${fmt(item.attempts)}</td>
        <td>${fmtDate(item.sent_at)}${sentMeta}</td>
        <td class="cell-ellipsis" title="${escapeHtml(item.last_error || "")}">${fmt(item.last_error)}</td>
        <td class="history-text"><details><summary title="${escapeHtml(text)}">${escapeHtml(preview)}</summary><pre class="log">${escapeHtml(text)}</pre></details></td>
        <td>${item.status === "failed" ? `<button class="btn small secondary" data-retry="${item.id}">Повторить</button>` : ""}</td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="10" class="muted">История пуста</td></tr>`;
  $$("#telegram-history-table button[data-retry]").forEach((button) => {
    button.addEventListener("click", async () => {
      try {
        await api(`/api/telegram/outbox/${button.dataset.retry}/retry`, { method: "POST" });
        await loadTelegramStatus();
        await loadTelegramHistory();
        toast("Уведомление возвращено в очередь");
      } catch (error) {
        toast(error.message, true);
      }
    });
  });
}

async function saveTelegram(event) {
  event.preventDefault();
  const token = $("#telegram-token").value.trim();
  const payload = {
    bot_name: $("#telegram-bot-name").value.trim(),
    chat_id: $("#telegram-chat-id").value.trim(),
    bot_token: token || null,
    clear_token: false,
    enabled: $("#telegram-enabled").checked,
    notify_new: $("#telegram-notify-new").checked,
    notify_price_drop: $("#telegram-notify-price-drop").checked,
    notify_reserved: $("#telegram-notify-reserved").checked,
    notify_errors: $("#telegram-notify-errors").checked,
    notify_429: $("#telegram-notify-429").checked,
    exclude_reserved: $("#telegram-exclude-reserved").checked,
    exclude_delivery: $("#telegram-exclude-delivery").checked,
  };
  try {
    await api("/api/settings/telegram", { method: "PUT", body: JSON.stringify(payload) });
    await loadTelegram();
    toast("Настройки Telegram сохранены");
  } catch (error) {
    toast(error.message, true);
  }
}

async function checkTelegram() {
  try {
    const result = await api("/api/telegram/check", { method: "POST" });
    $("#telegram-connection").textContent = result.ok
      ? `Подключение успешно: ${result.bot_name || ""} @${result.username || ""}`
      : `Ошибка (${result.error_type}): ${result.error}`;
  } catch (error) {
    $("#telegram-connection").textContent = `Ошибка: ${error.message}`;
  }
}

async function testTelegram() {
  try {
    const result = await api("/api/telegram/test", { method: "POST" });
    $("#telegram-connection").textContent = result.ok
      ? `Тестовое сообщение отправлено (message_id=${result.message_id})`
      : `Ошибка отправки: ${result.error}`;
  } catch (error) {
    $("#telegram-connection").textContent = `Ошибка: ${error.message}`;
  }
}

async function clearTelegram() {
  if (!confirm("Очистить настройки Telegram, включая сохранённый токен?")) return;
  try {
    await api("/api/settings/telegram", { method: "DELETE" });
    await loadTelegram();
    toast("Настройки Telegram очищены");
  } catch (error) {
    toast(error.message, true);
  }
}

async function loadTimezone() {
  const select = $("#timezone-select");
  if (!select) return;
  try {
    const data = await api("/api/settings/timezone");
    const groups = {};
    for (const option of data.options) {
      const group = option.group || "Другие";
      (groups[group] ||= []).push(option);
    }
    select.innerHTML = Object.entries(groups).map(([group, options]) =>
      `<optgroup label="${escapeHtml(group)}">${options.map((o) => `<option value="${escapeHtml(o.value)}">${escapeHtml(o.label)}</option>`).join("")}</optgroup>`
    ).join("");
    select.value = data.timezone;
    $("#timezone-current").textContent = `Сейчас: ${data.timezone} (по умолчанию ${data.default})`;
  } catch (error) {
    $("#timezone-current").textContent = `Не удалось загрузить часовой пояс: ${error.message}`;
  }
}

async function saveTimezone(event) {
  event.preventDefault();
  const select = $("#timezone-select");
  if (!select) return;
  try {
    const data = await api("/api/settings/timezone", {
      method: "PUT",
      body: JSON.stringify({ timezone: select.value }),
    });
    $("#timezone-current").textContent = `Сейчас: ${data.timezone} (по умолчанию ${data.default})`;
    toast("Часовой пояс сохранён");
    // Re-render the settings page data with the new timezone.
    await loadTelegram();
    await loadMaintenance();
  } catch (error) {
    toast(error.message, true);
  }
}

async function loadMaintenance() {
  const status = $("#maintenance-status");
  if (!status) return;
  try {
    const data = await api("/api/maintenance/status");
    const counts = data.counts || {};
    const total = data.total_accumulated ?? 0;
    status.textContent = data.can_cleanup
      ? `Накоплено записей: ${total}. Объявления: ${counts.listings ?? 0}, история цен: ${counts.price_history ?? 0}, история статусов: ${counts.listing_status_history ?? 0}, связи: ${counts.listing_searches ?? 0}, запуски: ${counts.scan_history ?? 0}, Telegram: ${(counts.telegram_outbox ?? 0) + (counts.telegram_delivery_history ?? 0) + (counts.telegram_suppressed_events ?? 0)}.`
      : `Очистка недоступна: ${data.reason || "не удалось подтвердить отсутствие активного сбора"}.`;
    const button = $("#db-cleanup");
    if (button) button.disabled = !data.can_cleanup;
    const lastBackup = $("#maintenance-last-backup");
    if (lastBackup) {
      lastBackup.textContent = data.last_backup
        ? `Последняя резервная копия: ${data.last_backup}`
        : "Резервных копий пока нет.";
    }
  } catch (error) {
    status.textContent = `Не удалось получить состояние базы: ${error.message}`;
  }
}

function openCleanupModal() {
  $("#cleanup-modal")?.classList.remove("hidden");
}

function closeCleanupModal() {
  $("#cleanup-modal")?.classList.add("hidden");
}

function renderCleanupResult(result) {
  const root = $("#cleanup-result");
  if (!root) return;
  const labels = {
    listings: "Объявления",
    price_history: "История цен",
    listing_status_history: "История статусов",
    listing_searches: "Связи объявление-поиск",
    scan_history: "История запусков",
    telegram_outbox: "Очередь Telegram",
    telegram_delivery_history: "История доставки Telegram",
    telegram_suppressed_events: "Подавленные уведомления",
  };
  const rows = Object.entries(result.deleted || {}).map(([table, count]) => `
    <tr><td>${escapeHtml(labels[table] || table)}</td><td>${escapeHtml(count)}</td></tr>
  `).join("");
  root.innerHTML = `
    <h3>Результат очистки</h3>
    <p>
      Удалено записей: <strong>${escapeHtml(result.total_deleted ?? 0)}</strong>.
      Сброшено поисков: ${escapeHtml(result.search_queries_reset ?? 0)}.
      Сброшено состояние планировщика: ${escapeHtml(result.scheduler_state_reset ?? 0)}.
    </p>
    <p class="muted">Резервная копия: <code>${escapeHtml(result.backup_path || "")}</code></p>
    <p class="muted">PRAGMA integrity_check: ${escapeHtml(result.integrity_check || "")}</p>
    <div class="table-wrap">
      <table class="cleanup-table">
        <thead><tr><th>Таблица</th><th>Удалено</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;
  root.classList.remove("hidden");
}

async function runCleanup() {
  const confirmButton = $("#cleanup-confirm");
  if (confirmButton) confirmButton.disabled = true;
  try {
    const result = await api("/api/maintenance/cleanup", {
      method: "POST",
      body: JSON.stringify({ confirm: true }),
    });
    closeCleanupModal();
    renderCleanupResult(result);
    await loadMaintenance();
    toast("База очищена. Создана резервная копия.");
  } catch (error) {
    toast(error.message, true);
  } finally {
    if (confirmButton) confirmButton.disabled = false;
  }
}

function bindCommon() {
  $("#refresh-dashboard")?.addEventListener("click", () => loadDashboard().catch((e) => toast(e.message, true)));
  $("#refresh-listings")?.addEventListener("click", () => loadListings(listingPage).catch((e) => toast(e.message, true)));
  $("#refresh-scans")?.addEventListener("click", () => loadScans(scanPage).catch((e) => toast(e.message, true)));
  $("#scheduler-refresh")?.addEventListener("click", () => loadScheduler().catch((e) => toast(e.message, true)));
  $("#scheduler-start")?.addEventListener("click", async () => {
    try { await api("/api/scheduler/start", { method: "POST" }); toast("Планировщик запускается"); await loadScheduler(); }
    catch (error) { toast(error.message, true); }
  });
  $("#scheduler-stop")?.addEventListener("click", async () => {
    try { await api("/api/scheduler/stop", { method: "POST" }); toast("Запрошена остановка"); await loadScheduler(); }
    catch (error) { toast(error.message, true); }
  });
  $("#add-search")?.addEventListener("click", () => openSearchModal());
  $("#search-cancel")?.addEventListener("click", closeSearchModal);
  $("#search-form")?.addEventListener("submit", submitSearchForm);
  $("#searches-table")?.addEventListener("click", handleSearchAction);
  $("#listing-filters")?.addEventListener("submit", (event) => { event.preventDefault(); loadListings(1).catch((e) => toast(e.message, true)); });
  $("#scan-filters")?.addEventListener("submit", (event) => { event.preventDefault(); loadScans(1).catch((e) => toast(e.message, true)); });
  $("#telegram-form")?.addEventListener("submit", saveTelegram);
  $("#telegram-clear")?.addEventListener("click", clearTelegram);
  $("#telegram-check")?.addEventListener("click", checkTelegram);
  $("#telegram-test")?.addEventListener("click", testTelegram);
  $("#timezone-form")?.addEventListener("submit", saveTimezone);
  $("#db-cleanup")?.addEventListener("click", openCleanupModal);
  $("#cleanup-cancel")?.addEventListener("click", closeCleanupModal);
  $("#cleanup-confirm")?.addEventListener("click", runCleanup);
  $("#db-maintenance-refresh")?.addEventListener("click", () => loadMaintenance().catch((e) => toast(e.message, true)));
  $("#toggle-token")?.addEventListener("click", () => {
    const input = $("#telegram-token");
    input.type = input.type === "password" ? "text" : "password";
    $("#toggle-token").textContent = input.type === "password" ? "Показать" : "Скрыть";
  });
}

async function init() {
  bindCommon();
  try {
    if (page === "dashboard") await loadDashboard();
    if (page === "searches") await loadSearches();
    if (page === "listings") { await loadSearches(); await loadListings(1); }
    if (page === "scheduler") await loadScheduler();
    if (page === "history") { await loadSearches(); await loadScans(1); }
    if (page === "settings") { await loadTelegram(); await loadTimezone(); await loadMaintenance(); }
    if (page === "listing_detail") await loadListingDetail();
  } catch (error) {
    toast(error.message, true);
  }
  if (["dashboard", "scheduler", "listings", "history"].includes(page)) {
    setInterval(() => {
      if (document.hidden) return;
      if (page === "dashboard") loadDashboard().catch(() => {});
      if (page === "scheduler") loadScheduler().catch(() => {});
      if (page === "listings") loadListings(listingPage).catch(() => {});
      if (page === "history") loadScans(scanPage).catch(() => {});
    }, 20000);
  }
}

document.addEventListener("DOMContentLoaded", init);
