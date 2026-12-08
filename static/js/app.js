const page = window.ACTIVE_PAGE || "dashboard";
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

const THEME_KEY = "avito-theme";
const THEME_MEDIA = window.matchMedia
  ? window.matchMedia("(prefers-color-scheme: dark)")
  : null;

function storedTheme() {
  try {
    const value = localStorage.getItem(THEME_KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch (error) {
    return null;
  }
}

function systemTheme() {
  return THEME_MEDIA && THEME_MEDIA.matches ? "dark" : "light";
}

function applyTheme(theme, persist) {
  const next = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", next);
  if (persist) {
    try {
      localStorage.setItem(THEME_KEY, next);
    } catch (error) {
      // Private mode / disabled storage: the theme still applies for this page.
    }
  }
  const button = $("#theme-toggle");
  if (button) {
    const label = next === "dark" ? "Светлая тема" : "Тёмная тема";
    button.setAttribute("title", label);
    button.setAttribute("aria-label", label);
    button.setAttribute("aria-pressed", next === "dark" ? "true" : "false");
  }
}

function initTheme() {
  // The inline script in base.html already set the initial attribute before
  // first paint; this call only syncs the toggle state and binds the handler.
  applyTheme(storedTheme() || systemTheme(), false);
  $("#theme-toggle")?.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme");
    applyTheme(current === "dark" ? "light" : "dark", true);
  });
  if (THEME_MEDIA) {
    const onChange = (event) => {
      // A manual choice always wins over the OS preference.
      if (storedTheme()) return;
      applyTheme(event.matches ? "dark" : "light", false);
    };
    if (THEME_MEDIA.addEventListener) {
      THEME_MEDIA.addEventListener("change", onChange);
    } else if (THEME_MEDIA.addListener) {
      THEME_MEDIA.addListener(onChange);
    }
  }
}

const SIDEBAR_KEY = "avito-sidebar-collapsed";
const MOBILE_BREAKPOINT = 900;

function isMobileViewport() {
  return window.innerWidth <= MOBILE_BREAKPOINT;
}

function storedSidebarCollapsed() {
  try {
    const value = localStorage.getItem(SIDEBAR_KEY);
    return value === "1" ? true : value === "0" ? false : null;
  } catch (error) {
    return null;
  }
}

function applySidebarCollapsed(collapsed, persist) {
  const shell = $("#app-shell");
  if (!shell) return;
  shell.classList.toggle("sidebar-collapsed", collapsed);
  const button = $("#sidebar-collapse");
  if (button) {
    const label = collapsed ? "Развернуть меню" : "Свернуть меню";
    button.setAttribute("title", label);
    button.setAttribute("aria-label", label);
    button.setAttribute("aria-expanded", collapsed ? "false" : "true");
  }
  if (persist) {
    try {
      localStorage.setItem(SIDEBAR_KEY, collapsed ? "1" : "0");
    } catch (error) {
      // Private mode / disabled storage: the state still applies for this page.
    }
  }
}

function openMobileSidebar() {
  const shell = $("#app-shell");
  if (!shell) return;
  shell.classList.add("sidebar-open");
  document.body.classList.add("sidebar-locked");
  const overlay = $("#sidebar-overlay");
  if (overlay) overlay.hidden = false;
  const toggle = $("#sidebar-toggle");
  if (toggle) toggle.setAttribute("aria-expanded", "true");
  const first = $("#sidebar .sidebar-link");
  if (first) first.focus();
}

function closeMobileSidebar() {
  const shell = $("#app-shell");
  if (!shell) return;
  shell.classList.remove("sidebar-open");
  document.body.classList.remove("sidebar-locked");
  const overlay = $("#sidebar-overlay");
  if (overlay) overlay.hidden = true;
  const toggle = $("#sidebar-toggle");
  if (toggle) {
    toggle.setAttribute("aria-expanded", "false");
    if (isMobileViewport()) toggle.focus();
  }
}

function initSidebar() {
  const shell = $("#app-shell");
  if (!shell) return;
  const stored = storedSidebarCollapsed();
  const collapsed = stored !== null ? stored : window.innerWidth <= 1200;
  applySidebarCollapsed(collapsed, false);

  $("#sidebar-collapse")?.addEventListener("click", () => {
    if (isMobileViewport()) {
      closeMobileSidebar();
      return;
    }
    applySidebarCollapsed(!shell.classList.contains("sidebar-collapsed"), true);
  });
  $("#sidebar-toggle")?.addEventListener("click", openMobileSidebar);
  $("#sidebar-overlay")?.addEventListener("click", closeMobileSidebar);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && shell.classList.contains("sidebar-open")) {
      closeMobileSidebar();
    }
  });
  window.addEventListener("resize", () => {
    if (!isMobileViewport()) closeMobileSidebar();
  });
}

function renderSidebarStatus(data) {
  const dot = $("#sidebar-status-dot");
  const text = $("#sidebar-status-text");
  const block = $("#sidebar-status");
  if (!dot || !text || !block) return;
  const running = Boolean(data.running);
  const collecting = Boolean(data.collecting);
  const label = running ? "Планировщик работает" : "Планировщик остановлен";
  const collection = collecting ? "Идёт сбор" : "Сбор не идёт";
  dot.className = `sidebar-status-dot ${
    collecting ? "collecting" : running ? "running" : "stopped"
  }`;
  text.textContent = `${label} · ${collection}`;
  block.title = `${label}; ${collection}`;
  block.setAttribute("aria-label", `${label}; ${collection}`);
}

async function loadSidebarStatus() {
  const dot = $("#sidebar-status-dot");
  const text = $("#sidebar-status-text");
  const block = $("#sidebar-status");
  if (!dot || !text || !block) return;
  try {
    renderSidebarStatus(await api("/api/scheduler/status"));
  } catch (error) {
    dot.className = "sidebar-status-dot unknown";
    text.textContent = "Статус недоступен";
    block.title = "Статус планировщика недоступен";
    block.setAttribute("aria-label", "Статус планировщика недоступен");
  }
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

const ICONS = {
  pencil:
    '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
  play: '<path d="M8 5v14l11-7z" fill="currentColor" stroke="none"/>',
  power:
    '<path d="M12 2v10"/><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/>',
  trash:
    '<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M10 11v6"/><path d="M14 11v6"/>',
  search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  tag:
    '<path d="M12.586 2.586A2 2 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.426 2.426 0 0 0 0-3.42z"/><circle cx="7.5" cy="7.5" r=".5" fill="currentColor"/>',
  sparkles:
    '<path d="m12 3-1.912 5.813a2 2 0 0 1-1.275 1.275L3 12l5.813 1.912a2 2 0 0 1 1.275 1.275L12 21l1.912-5.813a2 2 0 0 1 1.275-1.275L21 12l-5.813-1.912a2 2 0 0 1-1.275-1.275Z"/><path d="M5 3v4"/><path d="M19 17v4"/><path d="M3 5h4"/><path d="M17 19h4"/>',
  clock: '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
  activity: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  send: '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
  eye:
    '<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/>',
  "external-link":
    '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
};

function icon(name) {
  return `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${ICONS[name] || ""}</svg>`;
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

function fmtDateMinute(value) {
  // Discovery and publication times are shown without seconds.
  if (!value) return "—";
  const text = String(value);
  const match = text.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/);
  if (match) return escapeHtml(`${match[1]} ${match[2]}`);
  return escapeHtml(text);
}

function fmtDateOnly(value) {
  // Publication dates are often stored with day precision (00:00:00).  Show
  // them as a date, not as a misleading midnight timestamp.
  if (!value) return "—";
  const text = String(value);
  const match = text.match(/^(\d{4}-\d{2}-\d{2})/);
  if (match) return escapeHtml(match[1]);
  return escapeHtml(text);
}

function fmtPublishedDate(item) {
  // Publication dates with day precision are stored as 00:00:00; show them as
  // a date.  Hour/minute precision carries a real time, so keep it.
  // Only a date read from the listing detail page is exact; everything taken
  // from the search page (relative dates, JSON-LD) is approximate and gets a
  // leading "~".
  if (!item) return "—";
  if (item.published_at) {
    const precision = String(item.published_at_precision || "").toLowerCase();
    const source = String(item.published_at_source || "").toLowerCase();
    const prefix = source === "item-detail" ? "" : "~";
    if (precision && precision !== "day") {
      return `${prefix}${fmtDateMinute(item.published_at)}`;
    }
    return `${prefix}${fmtDateOnly(item.published_at)}`;
  }
  if (item.published_at_text) return fmt(item.published_at_text);
  return "—";
}

function publishedDate(item) {
  // The dashboard shows when the listing was published, not when it was
  // first discovered.  Fall back to Avito's visible relative text, then to a
  // dash; never silently substitute first_seen_at.
  return fmtPublishedDate(item);
}

function avitoUrl(url) {
  if (!url) return "";
  const value = String(url).trim();
  if (value.startsWith("/")) return `https://www.avito.ru${value}`;
  if (/^https?:\/\//i.test(value)) return value;
  return "";
}

function formatBytes(value) {
  const number = Number(value || 0);
  if (!Number.isFinite(number) || number <= 0) return "0 Б";
  if (number < 1024) return `${number} Б`;
  if (number < 1024 ** 2) return `${(number / 1024).toFixed(1)} КБ`;
  if (number < 1024 ** 3) return `${(number / 1024 ** 2).toFixed(1)} МБ`;
  return `${(number / 1024 ** 3).toFixed(2)} ГБ`;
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
    held: "warn",
    sending: "warn",
    sent: "ok",
    failed: "danger",
    filtered: "muted",
  };
  const cls = classes[status] || "unknown";
  return `<span class="badge ${cls}">${escapeHtml(status || "unknown")}</span>`;
}

function aiBadge(item) {
  if (!item.ai_verdict) return `<span class="muted">—</span>`;
  const classes = {
    priority: "ok",
    interesting: "ok",
    questionable: "warn",
    uninteresting: "danger",
    insufficient_data: "unknown",
  };
  const cls = classes[item.ai_verdict] || "unknown";
  const score = item.ai_score === null || item.ai_score === undefined ? "—" : item.ai_score;
  return `<span class="badge ${cls}" title="${escapeHtml(item.ai_verdict)}">${escapeHtml(score)} · ${escapeHtml(item.ai_verdict)}</span>`;
}

function listingStatusDot(status) {
  const value = status || {
    color: "gray",
    label: "Неизвестно",
    description: "Недостаточно данных для определения статуса",
  };
  const color = ["red", "yellow", "green", "gray"].includes(value.color)
    ? value.color
    : "gray";
  const description =
    value.description || "Недостаточно данных для определения статуса";
  return `<span class="listing-status ${color} compact" title="${escapeHtml(description)}" aria-label="${escapeHtml(description)}"><span class="dot"></span></span>`;
}

function aiScoreBadge(item) {
  if (!item.ai_verdict) return `<span class="muted">—</span>`;
  const classes = {
    priority: "ok",
    interesting: "ok",
    questionable: "warn",
    uninteresting: "danger",
    insufficient_data: "unknown",
  };
  const cls = classes[item.ai_verdict] || "unknown";
  const score =
    item.ai_score === null || item.ai_score === undefined
      ? "—"
      : item.ai_score;
  return `<span class="badge ${cls}" title="${escapeHtml(item.ai_verdict)}">${escapeHtml(score)}</span>`;
}

function secretStatusText(status, configured, okText, missingText) {
  if (status === "unreadable") {
    return "Сохранённый секрет повреждён или имеет неподдерживаемый формат. Введите значение заново.";
  }
  return configured ? okText : missingText;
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

function extensionApi(path, options = {}) {
  return api(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      "X-Extension-Source": "ui",
      ...(options.headers || {}),
    },
  });
}

function statCard(label, value) {
  return `<div class="stat"><div class="label">${escapeHtml(label)}</div><div class="value">${escapeHtml(value)}</div></div>`;
}

function eventItem(title, meta) {
  return `<div class="event"><div>${title}</div><div class="meta">${meta}</div></div>`;
}

let dashboardChartData = null;
let dashboardChartDays = 7;

async function loadDashboard() {
  try {
    const data = await api("/api/stats");
    renderDashboardSystem(data);
    renderDashboardStats(data);
    renderDashboardChart(data);
    renderDashboardActivity(data);
    renderDashboardListings(data);
    renderDashboardSubsystems(data);
    renderSidebarStatus(data.system?.scheduler || {});
    $("#dashboard-system")?.classList.remove("dashboard-stale");
  } catch (error) {
    // Keep the already rendered blocks; only mark the system block as stale.
    $("#dashboard-system")?.classList.add("dashboard-stale");
    const text = $("#system-app-text");
    if (text) text.textContent = "Не удалось обновить данные";
  }
}

function dashboardStatCard({ label, value, hint, href, iconName }) {
  const content = `
    <div class="dashboard-stat-top">
      <span class="dashboard-stat-icon">${icon(iconName)}</span>
      <span class="dashboard-stat-label">${escapeHtml(label)}</span>
    </div>
    <div class="dashboard-stat-value">${escapeHtml(value)}</div>
    ${hint ? `<div class="dashboard-stat-hint">${escapeHtml(hint)}</div>` : ""}
  `;
  return href
    ? `<a class="stat dashboard-stat" href="${escapeHtml(href)}">${content}</a>`
    : `<div class="stat dashboard-stat">${content}</div>`;
}

function renderDashboardStats(data) {
  const s = data.stats || {};
  const ai = data.ai || {};
  const aiPending = ai.auto_enabled ? ai.pending : ai.unanalyzed;
  const cards = [
    {
      label: "Активные поиски",
      value: s.enabled_searches ?? 0,
      hint: `из ${s.search_queries ?? 0}`,
      href: "/searches",
      iconName: "search",
    },
    {
      label: "Всего объявлений",
      value: s.total_listings ?? 0,
      hint: `активных ${s.active_listings ?? 0}`,
      href: "/listings",
      iconName: "tag",
    },
    {
      label: "Новые за сегодня",
      value: s.new_today ?? 0,
      hint: "по дате обнаружения",
      href: "/listings",
      iconName: "clock",
    },
    {
      label: "Ожидают AI-анализа",
      value: aiPending ?? 0,
      hint: ai.auto_enabled ? "в очереди авто-анализа" : "без анализа",
      href: "/ai-profiles",
      iconName: "sparkles",
    },
    {
      label: "AI-анализы за сегодня",
      value: ai.analyzed_today ?? 0,
      hint: `всего ${ai.total_analyzed ?? 0}`,
      href: "/ai-profiles",
      iconName: "activity",
    },
  ];
  const root = $("#stats-grid");
  if (root) root.innerHTML = cards.map(dashboardStatCard).join("");
}

function renderDashboardSystem(data) {
  const scheduler = data.system?.scheduler || {};
  const scanEvents = data.events?.scan_events || [];
  const lastScan = scanEvents[0] || null;
  const appDot = $("#system-app-dot");
  const appText = $("#system-app-text");
  if (appDot) appDot.className = "dashboard-status-dot ok";
  if (appText) appText.textContent = "Приложение работает";

  const schedulerEl = $("#system-scheduler");
  if (schedulerEl) {
    const running = Boolean(scheduler.running);
    schedulerEl.textContent = running ? "Работает" : "Остановлен";
    schedulerEl.className = `value ${running ? "ok" : "muted"}`;
  }
  const collectingEl = $("#system-collecting");
  if (collectingEl) {
    const collecting = Boolean(scheduler.collecting);
    collectingEl.textContent = collecting ? "Идёт сбор" : "Сбор не идёт";
    collectingEl.className = `value ${collecting ? "info" : "muted"}`;
  }
  const lastScanEl = $("#system-last-scan");
  if (lastScanEl) {
    lastScanEl.textContent = lastScan ? fmtDate(lastScan.event_at) : "—";
  }
  const resultEl = $("#system-last-result");
  if (resultEl) {
    if (!lastScan) {
      resultEl.textContent = "—";
      resultEl.className = "value muted";
    } else if (lastScan.event_kind === "error") {
      resultEl.textContent = "Ошибка";
      resultEl.className = "value danger";
    } else {
      resultEl.textContent = `Карточек ${lastScan.cards_found ?? 0} · новых ${lastScan.new_listings ?? 0}`;
      resultEl.className = "value ok";
    }
  }
  const errorEl = $("#system-last-error");
  if (errorEl) {
    const errorText = lastScan && lastScan.event_kind === "error"
      ? String(lastScan.errors || lastScan.status || "Ошибка сбора")
      : "";
    errorEl.textContent = errorText ? `Последний сбор: ${errorText}` : "";
    errorEl.classList.toggle("hidden", !errorText);
  }
}

function renderDashboardChart(data) {
  dashboardChartData = data.chart || null;
  const root = $("#dashboard-chart");
  if (!root) return;
  const points = dashboardChartData?.points || [];
  const visible = points.slice(-dashboardChartDays);
  if (!visible.length) {
    root.innerHTML = `<p class="muted">Нет данных для графика</p>`;
    return;
  }
  const max = Math.max(1, ...visible.map((point) => Number(point.count) || 0));
  const width = 720;
  const height = 220;
  const padding = { top: 16, right: 12, bottom: 28, left: 32 };
  const chartWidth = width - padding.left - padding.right;
  const chartHeight = height - padding.top - padding.bottom;
  const step = chartWidth / visible.length;
  const barWidth = Math.max(4, Math.min(28, step * 0.6));
  const bars = visible.map((point, index) => {
    const count = Number(point.count) || 0;
    const barHeight = count ? Math.max(2, (count / max) * chartHeight) : 0;
    const x = padding.left + step * index + (step - barWidth) / 2;
    const y = padding.top + chartHeight - barHeight;
    const label = point.date.slice(5);
    return `
      <g class="dashboard-chart-bar">
        <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barWidth.toFixed(1)}" height="${barHeight.toFixed(1)}" rx="3">
          <title>${escapeHtml(point.date)}: ${count}</title>
        </rect>
        <text x="${(x + barWidth / 2).toFixed(1)}" y="${height - 8}" text-anchor="middle">${escapeHtml(label)}</text>
        ${count ? `<text class="dashboard-chart-value" x="${(x + barWidth / 2).toFixed(1)}" y="${(y - 4).toFixed(1)}" text-anchor="middle">${count}</text>` : ""}
      </g>
    `;
  }).join("");
  const gridLines = [0, 0.5, 1].map((ratio) => {
    const y = padding.top + chartHeight * ratio;
    return `<line class="dashboard-chart-grid" x1="${padding.left}" y1="${y}" x2="${width - padding.right}" y2="${y}"/>`;
  }).join("");
  root.innerHTML = `
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Новые объявления по дням">
      ${gridLines}
      ${bars}
    </svg>
  `;
}

function dashboardActivity(data) {
  const e = data.events || {};
  const items = [];
  (e.scan_events || []).forEach((x) => {
    const isError = x.event_kind === "error";
    const isWarning = x.event_kind === "warning";
    const result = `карточек ${x.cards_found ?? 0} · новых ${x.new_listings ?? 0}`;
    const errorText = scanErrorText(x.errors);
    const detail = isError
      ? `${fmtDate(x.event_at)} · ${errorText || x.status || "Ошибка"}`
      : isWarning
        ? `${fmtDate(x.event_at)} · ${result} · ${errorText || "предупреждение"}`
        : `${fmtDate(x.event_at)} · ${result}`;
    items.push({
      kind: isError ? "error" : isWarning ? "warning" : "success",
      priority: isError ? 0 : isWarning ? 1 : 2,
      at: x.event_at,
      title: `Запуск #${x.id}: ${x.status}`,
      detail,
      hasDate: true,
    });
  });
  (e.price_changes || []).forEach((x) => {
    items.push({
      kind: "price",
      priority: 1,
      at: x.observed_at,
      title: `Цена: ${x.title || x.avito_id}`,
      detail: `${x.price ?? "—"} ₽`,
      status: listingStatusDot(x.status),
      ai: aiScoreBadge(x),
      link: x.url ? avitoLink(x.url) : "",
    });
  });
  (e.reservation_changes || []).forEach((x) => {
    items.push({
      kind: "reservation",
      priority: 1,
      at: x.observed_at,
      title: `Резерв: ${x.title || x.avito_id}`,
      detail: `${x.old_value ?? "—"} → ${x.new_value ?? "—"}`,
      status: listingStatusDot(x.status),
      ai: aiScoreBadge(x),
    });
  });
  (e.new_listings || []).forEach((x) => {
    items.push({
      kind: "new",
      priority: 3,
      at: x.first_seen_at,
      title: `Новое: ${x.title || x.avito_id}`,
      detail: x.location || "",
      status: listingStatusDot(x.status),
      ai: aiScoreBadge(x),
      link: x.url ? avitoLink(x.url) : "",
    });
  });
  items.sort((a, b) => {
    const byTime = String(b.at || "").localeCompare(String(a.at || ""));
    if (byTime !== 0) return byTime;
    return a.priority - b.priority;
  });
  return items.slice(0, 8);
}

function renderDashboardActivity(data) {
  const root = $("#events-scan-events");
  if (!root) return;
  const items = dashboardActivity(data);
  if (!items.length) {
    root.innerHTML = `<p class="muted">Событий пока нет</p>`;
    return;
  }
  const hasErrors = items.some((item) => item.kind === "error");
  const errorLine = hasErrors
    ? ""
    : `<p class="dashboard-no-errors">Ошибок нет</p>`;
  root.innerHTML = errorLine + items.map((item) => {
    const badge = item.kind === "error"
      ? `<span class="badge danger">ошибка</span>`
      : item.kind === "warning"
        ? `<span class="badge ok">успех</span> <span class="badge warn">предупреждение</span>`
        : item.kind === "success"
          ? `<span class="badge ok">сбор</span>`
          : item.kind === "price"
            ? `<span class="badge info">цена</span>`
            : item.kind === "reservation"
              ? `<span class="badge warn">резерв</span>`
              : `<span class="badge unknown">новое</span>`;
    const meta = item.hasDate
      ? escapeHtml(item.detail)
      : `${item.kind === "new" ? fmtDateMinute(item.at) : fmtDate(item.at)} · ${escapeHtml(item.detail)}`;
    return `<div class="event dashboard-event">
      <div class="dashboard-event-title">${badge} ${item.status || ""} ${item.ai || ""} ${escapeHtml(item.title)}</div>
      <div class="meta">${meta}${item.link ? ` · ${item.link}` : ""}</div>
    </div>`;
  }).join("");
}

function renderDashboardListings(data) {
  const root = $("#events-new");
  if (!root) return;
  const listings = (data.events?.new_listings || []).slice(0, 6);
  if (!listings.length) {
    root.innerHTML = `<p class="muted">Объявлений пока нет</p>`;
    return;
  }
  root.innerHTML = listings.map((x) => {
    const search = x.search_names || x.search_name || "";
    return `<div class="event dashboard-listing">
      <div class="dashboard-listing-title">
        ${listingStatusDot(x.status)} ${aiScoreBadge(x)}
        <a href="/listings/${encodeURIComponent(x.avito_id)}">${fmt(x.title)}</a>
        <span class="dashboard-listing-price">${fmt(x.price)} ₽</span>
      </div>
      <div class="meta">
        ${fmt(x.location)} · обнаружено ${fmtDateMinute(x.first_seen_at)}
        · опубликовано ${publishedDate(x)}
        ${search ? ` · ${fmt(search)}` : ""}
        · ${avitoLink(x.url)}
      </div>
    </div>`;
  }).join("");
}

function renderDashboardSubsystems(data) {
  const root = $("#dashboard-subsystems");
  if (!root) return;
  const ai = data.ai || {};
  const telegram = data.telegram || {};
  const aiState = ai.configured ? "Настроен" : "Не настроен";
  const telegramState = telegram.configured ? "Настроен" : "Не настроен";
  const aiPending = ai.auto_enabled ? ai.pending : ai.unanalyzed;
  const telegramPending =
    (telegram.pending || 0) + (telegram.held || 0) + (telegram.sending || 0);
  root.innerHTML = `
    <div class="subsystem-card">
      <div class="subsystem-head">
        <span class="subsystem-icon">${icon("sparkles")}</span>
        <h3>AI-анализ</h3>
        <span class="badge ${ai.configured ? "ok" : "unknown"}">${aiState}</span>
      </div>
      <div class="subsystem-grid-inner">
        <div><span class="label">Выполнено</span><span class="value">${fmt(ai.total_analyzed)}</span></div>
        <div><span class="label">Ожидают</span><span class="value">${fmt(aiPending)}</span></div>
        <div><span class="label">За сегодня</span><span class="value">${fmt(ai.analyzed_today)}</span></div>
        <div><span class="label">Средний score</span><span class="value">${fmt(ai.average_score)}</span></div>
      </div>
      <p class="muted">${ai.auto_enabled ? "Авто-анализ включён" : "Авто-анализ выключен"}${ai.model ? ` · ${escapeHtml(ai.model)}` : ""}</p>
      ${ai.last_error ? `<p class="subsystem-error">${escapeHtml(ai.last_error)}</p>` : ""}
    </div>
    <div class="subsystem-card">
      <div class="subsystem-head">
        <span class="subsystem-icon">${icon("send")}</span>
        <h3>Telegram</h3>
        <span class="badge ${telegram.configured ? "ok" : "unknown"}">${telegramState}</span>
      </div>
      <div class="subsystem-grid-inner">
        <div><span class="label">Ожидают</span><span class="value">${fmt(telegramPending)}</span></div>
        <div><span class="label">Отложено</span><span class="value">${fmt(telegram.held)}</span></div>
        <div><span class="label">Ошибки</span><span class="value">${fmt(telegram.failed)}</span></div>
        <div><span class="label">Отправлено</span><span class="value">${fmt(telegram.sent)}</span></div>
      </div>
      <p class="muted">${telegram.enabled ? "Уведомления включены" : "Уведомления выключены"}</p>
      ${telegram.last_error ? `<p class="subsystem-error">${escapeHtml(telegram.last_error)}</p>` : ""}
    </div>
  `;
}

let searchesCache = [];
let aiProfilesCache = [];

function searchStatusBadge(status) {
  if (!status) return `<span class="badge unknown">—</span>`;
  const cls = status === "success" ? "ok" : status === "error" ? "danger" : "warn";
  return `<span class="badge ${cls}">${escapeHtml(status)}</span>`;
}

async function loadSearches() {
  searchesCache = await api("/api/searches");
  const total = searchesCache.length;
  const active = searchesCache.filter((s) => s.enabled).length;
  const listings = searchesCache.reduce(
    (sum, s) => sum + Number(s.listing_count || 0),
    0
  );
  const setText = (selector, value) => {
    const el = $(selector);
    if (el) el.textContent = String(value ?? "—");
  };
  setText("#searches-total", total);
  setText("#searches-active", active);
  setText("#searches-disabled", total - active);
  setText("#searches-listings", listings);

  const tbody = $("#searches-table");
  if (tbody) {
    tbody.innerHTML = searchesCache.map((s) => {
      const telegram = s.telegram_enabled
        ? '<span class="badge ok">TG вкл</span>'
        : '<span class="badge unknown">TG выкл</span>';
      const aiFilter = s.ai_filter_enabled
        ? '<span class="badge info">AI-фильтр</span>'
        : "";
      const safeUrl = s.url ? avitoUrl(s.url) : "";
      return `
      <tr>
        <td data-label="Поиск">
          <a href="#" data-action="edit" data-id="${s.id}">${fmt(s.name)}</a>
          <div class="muted">#${s.id} · ${fmt(s.listing_count ?? 0)} объявлений</div>
        </td>
        <td class="url-cell" data-label="URL">${safeUrl ? `<a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(s.url)}">${fmt(s.url)}</a>` : fmt(s.url || "—")}</td>
        <td data-label="Интервал">${s.interval_minutes} мин</td>
        <td data-label="Вкл.">${s.enabled ? '<span class="badge ok">вкл</span>' : '<span class="badge unknown">выкл</span>'}</td>
        <td data-label="Запуски"><div class="muted">Последний: ${fmtDate(s.last_run_at)}</div><div class="muted">Следующий: ${fmtDate(s.next_run_at)}</div></td>
        <td data-label="Статус">${searchStatusBadge(s.last_status)}${s.last_error ? `<div class="search-error">${fmt(s.last_error)}</div>` : ""}</td>
        <td data-label="AI-профиль">
          <div>${fmt(s.ai_profile_name || "—")}</div>
          <div class="search-badges">${telegram}${aiFilter}</div>
        </td>
        <td class="actions icon-actions" data-label="Действия">
          <button type="button" class="btn small secondary icon-btn" data-action="edit" data-id="${s.id}" title="Изменить" aria-label="Изменить">${icon("pencil")}</button>
          <button type="button" class="btn small secondary icon-btn" data-action="toggle" data-id="${s.id}" title="${s.enabled ? "Отключить" : "Включить"}" aria-label="${s.enabled ? "Отключить" : "Включить"}">${icon("power")}</button>
          <button type="button" class="btn small icon-btn" data-action="run" data-id="${s.id}" title="Запустить" aria-label="Запустить">${icon("play")}</button>
          <button type="button" class="btn small danger icon-btn" data-action="delete" data-id="${s.id}" title="Удалить" aria-label="Удалить">${icon("trash")}</button>
        </td>
      </tr>
    `;
    }).join("") || `<tr><td colspan="8"><div class="listings-empty">Поисков пока нет</div></td></tr>`;
  }
  populateSearchSelects();
  populateSearchAIProfiles();
}

function populateSearchAIProfiles() {
  const select = $("#search-ai-profile");
  if (!select) return;
  const current = select.value;
  select.innerHTML = `<option value="">Нет</option>` + aiProfilesCache.map(
    (p) => `<option value="${p.id}">${escapeHtml(p.name)}${p.enabled ? "" : " (выкл)"}</option>`
  ).join("");
  select.value = current;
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

let telegramProfilesCache = [];
let telegramProfilesAll = [];

async function loadTelegramProfilesForSearch() {
  try {
    telegramProfilesCache = await api("/api/telegram/profiles/available");
  } catch (error) {
    telegramProfilesCache = [];
  }
  return telegramProfilesCache;
}

const TELEGRAM_BINDING_DEFAULTS = {
  notify_new_listings: true,
  notify_ai_analyzed: false,
  notify_ai_passed: false,
  min_ai_score: null,
  notify_price_drop: true,
  notify_reserved: true,
  notify_errors: true,
  notify_429: true,
};

function telegramBindingFor(profileId, bindings) {
  const found = (bindings || []).find(
    (item) => Number(item.id ?? item.profile_id) === Number(profileId)
  );
  return { ...TELEGRAM_BINDING_DEFAULTS, ...(found || {}) };
}

function renderSearchTelegramProfiles(selectedBindings) {
  const root = $("#search-telegram-profiles");
  if (!root) return;
  const bindings = Array.isArray(selectedBindings) ? selectedBindings : [];
  const selected = new Set(
    bindings.map((item) => Number(item.id ?? item.profile_id))
  );
  root.innerHTML = telegramProfilesCache.length
    ? telegramProfilesCache
        .map((profile) => {
          const binding = telegramBindingFor(profile.id, bindings);
          const checked = selected.has(Number(profile.id));
          return `
        <div class="telegram-binding" data-profile-id="${profile.id}">
          <label class="checkbox">
            <input type="checkbox" class="search-telegram-profile" value="${profile.id}" ${checked ? "checked" : ""}>
            ${escapeHtml(profile.name)} <span class="muted">(${escapeHtml(profile.chat_id_masked)})</span>
          </label>
          <details class="telegram-binding-details ${checked ? "" : "hidden"}">
            <summary>Настройки уведомлений</summary>
            <label class="checkbox"><input type="checkbox" class="binding-new" ${binding.notify_new_listings ? "checked" : ""}> Новые объявления</label>
            <label class="checkbox"><input type="checkbox" class="binding-ai-analyzed" ${binding.notify_ai_analyzed ? "checked" : ""}> Только после AI-анализа</label>
            <label class="checkbox"><input type="checkbox" class="binding-ai-passed" ${binding.notify_ai_passed ? "checked" : ""}> Только прошедшие AI-фильтр</label>
            <span class="binding-hint muted">Требует включённого AI-фильтра поиска с заданными критериями</span>
            <label>Минимальный AI Score
              <input type="number" class="binding-min-score" min="0" max="100" value="${binding.min_ai_score ?? ""}" placeholder="нет ограничения">
            </label>
            <label class="checkbox"><input type="checkbox" class="binding-price-drop" ${binding.notify_price_drop ? "checked" : ""}> Снижение цены</label>
            <label class="checkbox"><input type="checkbox" class="binding-reserved" ${binding.notify_reserved ? "checked" : ""}> Резервирование</label>
            <label class="checkbox"><input type="checkbox" class="binding-errors" ${binding.notify_errors ? "checked" : ""}> Ошибки поиска</label>
            <label class="checkbox"><input type="checkbox" class="binding-429" ${binding.notify_429 ? "checked" : ""}> HTTP 429</label>
          </details>
        </div>`;
        })
        .join("")
    : `<p class="muted">Нет активных Telegram-профилей. Добавьте их в настройках.</p>`;
}

function updateBindingAiPassedState() {
  const enabled = Boolean($("#search-ai-filter-enabled")?.checked);
  const hasCriteria =
    Boolean($("#search-ai-min-score")?.value) ||
    $$(".search-ai-verdict").some((checkbox) => checkbox.checked);
  const applicable = enabled && hasCriteria;
  $$(".binding-ai-passed").forEach((checkbox) => {
    checkbox.disabled = !applicable;
    const hint = checkbox.closest("label")?.nextElementSibling;
    if (hint && hint.classList.contains("binding-hint")) {
      hint.classList.toggle("hidden", applicable);
    }
  });
}

function openSearchModal(search = null) {
  $("#search-modal").classList.remove("hidden");
  $("#search-modal-title").textContent = search ? "Изменить поиск" : "Добавить поиск";
  $("#search-id").value = search ? search.id : "";
  $("#search-name").value = search ? search.name : "";
  $("#search-url").value = search ? search.url : "";
  $("#search-interval").value = search ? search.interval_minutes : 60;
  $("#search-enabled").checked = search ? Boolean(search.enabled) : true;
  populateSearchAIProfiles();
  $("#search-ai-profile").value = search && search.ai_profile_id ? String(search.ai_profile_id) : "";
  $("#search-telegram-enabled").checked = search ? Boolean(search.telegram_enabled) : true;
  $("#search-ai-filter-enabled").checked = search ? Boolean(search.ai_filter_enabled) : false;
  $("#search-ai-min-score").value =
    search && search.ai_min_score !== null && search.ai_min_score !== undefined
      ? search.ai_min_score
      : "";
  $("#search-ai-unanalyzed-policy").value = search
    ? search.ai_unanalyzed_policy || "send"
    : "send";
  const allowed = new Set(search ? search.ai_allowed_verdicts || [] : []);
  $$(".search-ai-verdict").forEach((checkbox) => {
    checkbox.checked = allowed.has(checkbox.value);
  });
  const selectedBindings = search
    ? search.telegram_bindings && search.telegram_bindings.length
      ? search.telegram_bindings
      : (search.telegram_profile_ids || []).map((id) => ({ id }))
    : [];
  renderSearchTelegramProfiles(selectedBindings);
  updateBindingAiPassedState();
  if (!telegramProfilesCache.length) {
    loadTelegramProfilesForSearch().then(() => {
      renderSearchTelegramProfiles(selectedBindings);
      updateBindingAiPassedState();
    });
  }
}

function closeSearchModal() {
  $("#search-modal").classList.add("hidden");
}

async function submitSearchForm(event) {
  event.preventDefault();
  const id = $("#search-id").value;
  const profileValue = $("#search-ai-profile").value;
  const minScore = $("#search-ai-min-score").value;
  const payload = {
    name: $("#search-name").value.trim(),
    url: $("#search-url").value.trim(),
    interval_minutes: Number($("#search-interval").value),
    enabled: $("#search-enabled").checked,
    ai_profile_id: profileValue ? Number(profileValue) : null,
    clear_ai_profile: !profileValue,
    telegram_enabled: $("#search-telegram-enabled").checked,
    ai_filter_enabled: $("#search-ai-filter-enabled").checked,
    ai_min_score: minScore ? Number(minScore) : null,
    ai_allowed_verdicts: $$(".search-ai-verdict")
      .filter((checkbox) => checkbox.checked)
      .map((checkbox) => checkbox.value),
    ai_unanalyzed_policy: $("#search-ai-unanalyzed-policy").value,
    telegram_profile_ids: $$(".search-telegram-profile")
      .filter((checkbox) => checkbox.checked)
      .map((checkbox) => Number(checkbox.value)),
    telegram_bindings: $$(".telegram-binding")
      .filter(
        (wrapper) =>
          wrapper.querySelector(".search-telegram-profile")?.checked
      )
      .map((wrapper) => {
        const field = (selector) => wrapper.querySelector(selector);
        const minScore = field(".binding-min-score")?.value;
        return {
          profile_id: Number(wrapper.dataset.profileId),
          notify_new_listings: Boolean(field(".binding-new")?.checked),
          notify_ai_analyzed: Boolean(
            field(".binding-ai-analyzed")?.checked
          ),
          notify_ai_passed: Boolean(field(".binding-ai-passed")?.checked),
          min_ai_score: minScore ? Number(minScore) : null,
          notify_price_drop: Boolean(
            field(".binding-price-drop")?.checked
          ),
          notify_reserved: Boolean(field(".binding-reserved")?.checked),
          notify_errors: Boolean(field(".binding-errors")?.checked),
          notify_429: Boolean(field(".binding-429")?.checked),
        };
      }),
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
  const button = event.target.closest("[data-action]");
  if (!button) return;
  event.preventDefault();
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

function listingFilterValues() {
  return {
    search_id: $("#filter-search")?.value || "",
    price_min: $("#filter-price-min")?.value || "",
    price_max: $("#filter-price-max")?.value || "",
    location: $("#filter-location")?.value.trim() || "",
    reserved: $("#filter-reserved")?.value || "",
    shipping: $("#filter-shipping")?.value || "",
    ready: $("#filter-ready")?.value || "",
    ai_verdict: $("#filter-ai-verdict")?.value || "",
    ai_score_min: $("#filter-ai-score-min")?.value || "",
    ai_score_max: $("#filter-ai-score-max")?.value || "",
    ai_analyzed: $("#filter-ai-analyzed")?.value || "",
    new_only: Boolean($("#filter-new")?.checked),
    price_changed: Boolean($("#filter-price-changed")?.checked),
    sort: $("#filter-sort")?.value || "first_seen_desc",
  };
}

function activeFilterCount() {
  const values = listingFilterValues();
  let count = 0;
  for (const key of [
    "search_id",
    "price_min",
    "price_max",
    "location",
    "reserved",
    "shipping",
    "ready",
    "ai_verdict",
    "ai_score_min",
    "ai_score_max",
    "ai_analyzed",
  ]) {
    if (values[key]) count += 1;
  }
  if (values.new_only) count += 1;
  if (values.price_changed) count += 1;
  return count;
}

function updateFilterCount() {
  const count = activeFilterCount();
  const badge = $("#filter-count");
  if (badge) {
    badge.textContent = String(count);
    badge.classList.toggle("hidden", count === 0);
  }
  const toggle = $("#toggle-advanced-filters");
  const panel = $("#advanced-filters");
  if (toggle && panel) {
    toggle.setAttribute(
      "aria-expanded",
      panel.classList.contains("hidden") ? "false" : "true"
    );
  }
}

function resetListingFilters() {
  const form = $("#listing-filters");
  if (!form) return;
  form.querySelectorAll("input, select").forEach((input) => {
    if (input.type === "checkbox") {
      input.checked = false;
    } else if (input.tagName === "SELECT") {
      input.selectedIndex = 0;
    } else {
      input.value = "";
    }
  });
  const sort = $("#filter-sort");
  if (sort) sort.value = "first_seen_desc";
  updateFilterCount();
  loadListings(1).catch((error) => toast(error.message, true));
}

function toggleAdvancedFilters() {
  const panel = $("#advanced-filters");
  const toggle = $("#toggle-advanced-filters");
  if (!panel || !toggle) return;
  const hidden = panel.classList.toggle("hidden");
  toggle.setAttribute("aria-expanded", hidden ? "false" : "true");
}

async function loadListings(pageNumber = 1) {
  listingPage = pageNumber;
  const values = listingFilterValues();
  const params = new URLSearchParams();
  for (const key of [
    "search_id",
    "price_min",
    "price_max",
    "location",
    "reserved",
    "shipping",
    "ready",
    "ai_verdict",
    "ai_score_min",
    "ai_score_max",
    "ai_analyzed",
  ]) {
    if (values[key]) params.set(key, values[key]);
  }
  if (values.new_only) params.set("new_only", "true");
  if (values.price_changed) params.set("price_changed", "true");
  params.set("sort", values.sort);
  params.set("page", pageNumber);
  params.set("page_size", "25");

  const data = await api(`/api/listings?${params.toString()}`);
  const summary = data.summary || {};
  const setText = (selector, value) => {
    const el = $(selector);
    if (el) el.textContent = String(value ?? "—");
  };
  setText("#summary-total", summary.total);
  setText("#summary-new", summary.new_24h);
  setText("#summary-reserved", summary.reserved);
  setText("#summary-analyzed", summary.analyzed);

  const rows = data.items.map((x) => {
    const detailUrl = `/listings/${encodeURIComponent(x.avito_id)}`;
    const avito = x.url ? avitoUrl(x.url) : "";
    const published = x.published_at
      ? ` · опубл. ${fmtPublishedDate(x)}`
      : "";
    return `
      <tr>
        <td data-label="Статус" class="listing-status-cell">${listingStatusDot(x.status)}</td>
        <td data-label="Объявление" class="listing-title-cell">
          <a class="listing-title-link" href="${detailUrl}">${fmt(x.title)}</a>
          <div class="listing-sub">${fmt(x.price)} ₽${published}</div>
        </td>
        <td data-label="Город" class="listing-city-cell">${fmt(x.location)}</td>
        <td data-label="Поиск" class="listing-search-cell">${fmt(x.search_names)}</td>
        <td data-label="Обнаружено" class="listing-date-cell">${fmtDateMinute(x.first_seen_at)}</td>
        <td data-label="AI" class="listing-ai-cell">${aiScoreBadge(x)}</td>
        <td data-label="Действия" class="listing-actions-cell">
          <div class="icon-actions">
            <a class="btn small secondary icon-btn" href="${detailUrl}"
               title="Открыть карточку" aria-label="Открыть карточку">${icon("eye")}</a>
            ${avito ? `<a class="btn small secondary icon-btn" href="${escapeHtml(avito)}"
               target="_blank" rel="noopener noreferrer"
               title="Открыть на Avito" aria-label="Открыть на Avito">${icon("external-link")}</a>` : ""}
          </div>
        </td>
      </tr>
    `;
  }).join("");

  $("#listings-table").innerHTML = rows || `
    <tr class="listings-empty-row">
      <td colspan="7">
        <div class="listings-empty">
          <p>Ничего не найдено</p>
          <button type="button" class="btn secondary small" id="empty-reset-filters">Сбросить фильтры</button>
        </div>
      </td>
    </tr>
  `;
  $("#empty-reset-filters")?.addEventListener("click", resetListingFilters);
  updateFilterCount();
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
    let profiles = [];
    try {
      profiles = await api("/api/ai/profiles");
    } catch (_) {}
    root.innerHTML = `
      <div class="panel">
        <h2>${fmt(l.title)}</h2>
        <div class="detail-grid">
          <div class="item"><div class="label">Статус</div>${listingStatusDot(l.status)}</div>
          <div class="item"><div class="label">Цена</div>${fmt(l.price)}</div>
          <div class="item"><div class="label">Город</div>${fmt(l.location)}</div>
          <div class="item"><div class="label">Публикация</div>${fmtPublishedDate(l)}${l.published_at_text ? ` · ${fmt(l.published_at_text)}` : ""}</div>
          <div class="item"><div class="label">Источник даты</div>${fmt(l.published_at_source)} / ${fmt(l.published_at_confidence)}</div>
          <div class="item"><div class="label">Первое обнаружение</div>${fmtDateMinute(l.first_seen_at)}</div>
          <div class="item"><div class="label">Последнее обнаружение</div>${fmtDateMinute(l.last_seen_at)}</div>
          <div class="item"><div class="label">Резерв</div>${triBadge(l.is_reserved, "зарезервировано", "нет")}</div>
          <div class="item"><div class="label">Доставка</div>${triBadge(l.shipping_available)}</div>
          <div class="item"><div class="label">Готов к отправке</div>${triBadge(l.ready_to_ship)}</div>
          <div class="item"><div class="label">Ссылка</div>${avitoUrl(l.url) ? `<a href="${escapeHtml(avitoUrl(l.url))}" target="_blank" rel="noopener">Открыть Avito</a>` : "—"}</div>
        </div>
        <p class="muted">Поиски: ${fmt(l.search_names)}</p>
      </div>
      <div class="panel" id="ai-analysis-panel">
        <h2>AI-анализ</h2>
        ${renderAIAnalysisPanel(data.ai_analysis, profiles, l.avito_id)}
      </div>
      <div class="grid-2">
        <div class="panel"><h2>История цен</h2>${renderHistoryTable(data.price_history, ["observed_at", "price"])}</div>
        <div class="panel"><h2>История статусов</h2>${renderHistoryTable(data.status_history, ["observed_at", "status_type", "old_value", "new_value", "source_text"])}</div>
      </div>
      <div class="panel"><h2>Поисковые запросы</h2>${renderHistoryTable(data.searches, ["search_id", "search_name", "first_found_at", "last_found_at"])}</div>
    `;
    $("#ai-analyze-button")?.addEventListener("click", () => runListingAIAnalysis(l.avito_id));
  } catch (error) {
    root.innerHTML = `<p class="muted">${escapeHtml(error.message)}</p>`;
  }
}

function renderAIAnalysisPanel(analysis, profiles, avitoId) {
  const activeProfiles = (profiles || []).filter((p) => p.enabled);
  const profileOptions = activeProfiles.map(
    (p) => `<option value="${p.id}">${escapeHtml(p.name)} (v${p.version})</option>`
  ).join("");
  const controls = `
    <div class="ai-analysis-controls">
      <label>Профиль для анализа
        <select id="ai-analysis-profile">
          <option value="">Авто (по привязанным поискам)</option>
          ${profileOptions}
        </select>
      </label>
      <button class="btn" id="ai-analyze-button" data-avito-id="${escapeHtml(avitoId)}">${analysis ? "Повторить анализ" : "Анализировать"}</button>
    </div>
    <p class="muted" id="ai-analysis-status"></p>
  `;
  if (!analysis) {
    return `${controls}<p class="muted">AI-анализ ещё не выполнялся.</p>`;
  }
  const result = analysis.result || {};
  return `
    ${controls}
    <div class="ai-result-grid">
      <div class="item"><div class="label">Score</div><div class="value">${escapeHtml(result.score ?? "—")}</div></div>
      <div class="item"><div class="label">Verdict</div><div class="value">${escapeHtml(result.verdict || "—")}</div></div>
      <div class="item"><div class="label">Confidence</div><div class="value">${escapeHtml(result.confidence || "—")}</div></div>
      <div class="item"><div class="label">Профиль</div><div class="value">${escapeHtml(analysis.profile_name || "—")} v${escapeHtml(analysis.profile_version ?? "—")}</div></div>
      <div class="item"><div class="label">Модель</div><div class="value">${escapeHtml(analysis.model || "—")}</div></div>
      <div class="item"><div class="label">Проанализировано</div><div class="value">${fmtDate(analysis.analyzed_at)}</div></div>
    </div>
    <div class="ai-result-section"><h3>Заключение</h3><p>${escapeHtml(result.summary || "—")}</p></div>
    ${renderAIList("Положительные факторы", result.positive_factors)}
    ${renderAIList("Отрицательные факторы", result.negative_factors)}
    ${renderAIList("Неизвестные факторы", result.unknown_factors)}
    ${renderAIList("Риски", result.risks)}
    ${renderAIList("Evidence", result.evidence)}
    <div class="ai-result-section"><h3>Рекомендация</h3><p>${escapeHtml(result.recommendation || "—")}</p></div>
  `;
}

async function runListingAIAnalysis(avitoId) {
  const button = $("#ai-analyze-button");
  const status = $("#ai-analysis-status");
  const select = $("#ai-analysis-profile");
  const profileId = select && select.value ? Number(select.value) : null;
  if (button) button.disabled = true;
  if (status) status.textContent = "Анализ выполняется…";
  try {
    const data = await api(`/api/listings/${encodeURIComponent(avitoId)}/ai-analysis`, {
      method: "POST",
      body: JSON.stringify({ profile_id: profileId }),
    });
    if (!data.ok) {
      if (data.error_code === "ambiguous_profile" && data.profiles && select) {
        select.innerHTML = `<option value="">Выберите профиль</option>` + data.profiles
          .map((p) => `<option value="${p.id}">${escapeHtml(p.name)} (v${p.version})</option>`)
          .join("");
        if (status) status.textContent = "Объявление найдено несколькими профилями. Выберите профиль и повторите.";
      } else if (status) {
        status.textContent = `Ошибка (${data.error_code || "unknown"}): ${data.error || "неизвестная ошибка"}`;
      }
      return;
    }
    await loadListingDetail();
    toast("AI-анализ сохранён");
  } catch (error) {
    if (status) status.textContent = `Ошибка: ${error.message}`;
  } finally {
    if (button) button.disabled = false;
  }
}

function renderHistoryTable(rows, columns) {
  if (!rows || !rows.length) return `<p class="muted">Нет данных</p>`;
  return `<div class="table-wrap"><table><thead><tr>${columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${columns.map((c) => `<td>${c.endsWith("_at") ? fmtDate(row[c]) : fmt(row[c])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

// Distance in pixels within which the log counts as scrolled to its tail.
const SCHEDULER_LOG_TAIL_SLACK = 24;

function schedulerLogAtTail(log) {
  if (!log) return true;
  return log.scrollHeight - log.scrollTop - log.clientHeight <= SCHEDULER_LOG_TAIL_SLACK;
}

function syncSchedulerLogTailButton() {
  const log = $("#scheduler-log");
  const button = $("#scheduler-log-tail");
  if (!log || !button) return;
  button.disabled = schedulerLogAtTail(log);
}

function scrollSchedulerLogToTail() {
  const log = $("#scheduler-log");
  if (!log) return;
  const reduceMotion = window.matchMedia
    ? window.matchMedia("(prefers-reduced-motion: reduce)").matches
    : false;
  log.scrollTo({ top: log.scrollHeight, behavior: reduceMotion ? "auto" : "smooth" });
  syncSchedulerLogTailButton();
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
  const logEl = $("#scheduler-log");
  if (logEl) {
    // Keep the reader's position: follow new lines only when already at the tail.
    const wasAtTail = schedulerLogAtTail(logEl);
    const previousScrollTop = logEl.scrollTop;
    logEl.textContent = log.lines.join("\n") || "Лог пуст";
    logEl.scrollTop = wasAtTail ? logEl.scrollHeight : previousScrollTop;
    syncSchedulerLogTailButton();
  }
  renderManualState(data.manual);
}

let scanPage = 1;

function scanStatusBadge(status) {
  const classes = {
    success: "ok",
    failed: "danger",
    error: "danger",
    running: "warn",
  };
  const labels = {
    success: "успех",
    failed: "ошибка",
    error: "ошибка",
    running: "выполняется",
  };
  const cls = classes[status] || "unknown";
  return `<span class="badge ${cls}">${escapeHtml(labels[status] || status || "—")}</span>`;
}

function isDiagnosticWarning(message) {
  const text = String(message || "").trim().toLowerCase();
  return (
    text.startsWith("warning:") ||
    text.includes("xhr/fetch returned 429") ||
    text.includes("xhr/fetch 429")
  );
}

function scanErrorList(errors) {
  if (!errors) return [];
  try {
    const parsed = JSON.parse(errors);
    return (Array.isArray(parsed) ? parsed.map(String) : [String(parsed)])
      .filter(Boolean);
  } catch (_) {
    return [String(errors)].filter(Boolean);
  }
}

function scanErrorText(errors) {
  return scanErrorList(errors)
    .map((item) => item.replace(/^warning:\s*/i, ""))
    .join("; ");
}

function scanErrors(errors) {
  const list = scanErrorList(errors);
  if (!list.length) return "—";
  const text = list
    .map((item) => item.replace(/^warning:\s*/i, ""))
    .join("; ");
  const warningOnly = list.every(isDiagnosticWarning);
  const cls = warningOnly ? "warn" : "danger";
  return `<span class="badge ${cls}" title="${escapeHtml(text)}">${escapeHtml(historyPreview(text, 60))}</span>`;
}

function resetScanFilters() {
  const search = $("#scan-search");
  const status = $("#scan-status");
  if (search) search.value = "";
  if (status) status.value = "";
  loadScans(1).catch((error) => toast(error.message, true));
}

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
  const summary = data.summary || {};
  const setText = (selector, value) => {
    const el = $(selector);
    if (el) el.textContent = String(value ?? "—");
  };
  setText("#history-total", summary.total);
  setText("#history-success", summary.success);
  setText("#history-failed", summary.failed);
  setText("#history-running", summary.running);

  $("#scans-table").innerHTML = data.items.map((x) => {
    const finished = x.finished_at
      ? `<div class="muted">завершён ${fmtDate(x.finished_at)}</div>`
      : "";
    const duration =
      x.duration_seconds === null || x.duration_seconds === undefined
        ? "—"
        : `${Number(x.duration_seconds).toFixed(1)} с`;
    return `
      <tr>
        <td data-label="Начало">
          <div>${fmtDate(x.started_at)}</div>
          ${finished}
        </td>
        <td data-label="Поиск">${fmt(x.search_name || x.search_id)}</td>
        <td data-label="Тип события">${scanStatusBadge(x.status)}</td>
        <td data-label="Результат">
          <div class="muted">карточек ${fmt(x.cards_found)} · новых ${fmt(x.new_listings)}</div>
          <div class="muted">обновлено ${fmt(x.updated_listings)}</div>
        </td>
        <td data-label="Ошибки">${scanErrors(x.errors)}</td>
        <td data-label="Длительность">${duration}</td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="6"><div class="listings-empty">Запусков пока нет</div></td></tr>`;
  renderPagination("#scans-pagination", data, loadScans);
}

let settingsAIData = null;
let settingsTelegramData = null;
let telegramProxyEntries = [];

function renderSettingsSummary() {
  const ai = $("#settings-ai-state");
  const telegram = $("#settings-telegram-state");
  if (ai) {
    const configured = Boolean(
      settingsAIData &&
        settingsAIData.base_url &&
        settingsAIData.model &&
        settingsAIData.api_key_configured
    );
    ai.textContent = configured ? "Настроен" : "Не настроен";
    ai.className = `value ${configured ? "ok" : "muted"}`;
  }
  if (telegram) {
    const configured = Boolean(
      settingsTelegramData &&
        settingsTelegramData.token_configured &&
        settingsTelegramData.chat_id
    );
    telegram.textContent = configured ? "Настроен" : "Не настроен";
    telegram.className = `value ${configured ? "ok" : "muted"}`;
  }
}

let settingsNavLockUntil = 0;

function showSettingsSection(section) {
  const target = document.getElementById(`settings-${section}`);
  if (!target) return;
  // Keep the clicked item active while the smooth scroll is in progress; the
  // IntersectionObserver would otherwise briefly highlight a passing section.
  settingsNavLockUntil = Date.now() + 700;
  target.scrollIntoView({ behavior: "smooth", block: "start" });
  $$(".settings-nav-item").forEach((item) => {
    item.classList.toggle("active", item.dataset.section === section);
  });
  const select = $("#settings-section-select");
  if (select) select.value = section;
  if (history.replaceState) {
    history.replaceState(null, "", `#settings-${section}`);
  }
}

function initSettingsNav() {
  const sections = $$(".settings-section");
  if (!sections.length) return;
  $$(".settings-nav-item").forEach((item) => {
    item.addEventListener("click", (event) => {
      event.preventDefault();
      showSettingsSection(item.dataset.section);
    });
  });
  $("#settings-section-select")?.addEventListener("change", (event) => {
    showSettingsSection(event.target.value);
  });
  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver(
      (entries) => {
        if (Date.now() < settingsNavLockUntil) return;
        const visible = entries
          .filter((entry) => entry.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
        if (!visible) return;
        const section = visible.target.dataset.section;
        $$(".settings-nav-item").forEach((item) => {
          item.classList.toggle("active", item.dataset.section === section);
        });
        const select = $("#settings-section-select");
        if (select) select.value = section;
      },
      { rootMargin: "-20% 0px -60% 0px", threshold: [0, 0.25, 0.5] }
    );
    sections.forEach((section) => observer.observe(section));
  }
  const hash = location.hash.replace("#settings-", "");
  if (hash && document.getElementById(`settings-${hash}`)) {
    showSettingsSection(hash);
  }
}

const TELEGRAM_PROXY_MODE_LABELS = {
  auto: "автоматически (напрямую, иначе прокси)",
  direct: "только напрямую",
  proxy: "только через прокси",
};

function telegramProxyDisplay(raw) {
  const entry = telegramProxyEntries.find((item) => item.raw === raw);
  return entry ? entry.display : "";
}

function renderTelegramProxyOptions(entries, selectedRaw) {
  telegramProxyEntries = entries || [];
  const select = $("#telegram-proxy-selected");
  if (!select) return;
  const valid = telegramProxyEntries.filter((entry) => entry.valid);
  select.innerHTML = valid.length
    ? valid
        .map(
          (entry) =>
            `<option value="${escapeHtml(entry.raw)}">${escapeHtml(entry.display)}</option>`
        )
        .join("")
    : `<option value="">Нет прокси в списке</option>`;
  if (selectedRaw && valid.some((entry) => entry.raw === selectedRaw)) {
    select.value = selectedRaw;
  }
  updateTelegramProxyFields();
}

function updateTelegramProxyFields() {
  const mode = $("#telegram-proxy-mode")?.value || "auto";
  const selection = $("#telegram-proxy-selection")?.value || "auto";
  const selectionRow = $("#telegram-proxy-selection-row");
  const selectedRow = $("#telegram-proxy-selected-row");
  const hint = $("#telegram-proxy-hint");
  if (selectionRow) selectionRow.classList.toggle("hidden", mode === "direct");
  if (selectedRow) {
    selectedRow.classList.toggle(
      "hidden",
      mode === "direct" || selection !== "manual"
    );
  }
  if (!hint) return;
  if (mode === "direct") {
    hint.textContent = "Прокси не используется.";
    return;
  }
  if (selection === "manual") {
    hint.textContent =
      "Используется только выбранный прокси; автоматического переключения на другой нет.";
  } else {
    hint.textContent =
      "Прокси берётся из существующего списка; при сетевой ошибке транспорт переходит к следующему.";
  }
  if ($("#telegram-proxy-require-check")?.checked) {
    hint.textContent +=
      " Учитываются только прокси, прошедшие проверку в разделе «Прокси».";
  }
}

function renderTelegramTransportStatus(data) {
  const root = $("#telegram-transport-status");
  if (!root) return;
  const mode =
    TELEGRAM_PROXY_MODE_LABELS[data.proxy_mode] || data.proxy_mode || "—";
  const parts = [`Режим: ${mode}`];
  if (data.proxy_mode !== "direct") {
    if (data.proxy_selection === "manual") {
      const display = telegramProxyDisplay(data.proxy_selected || "");
      parts.push(`прокси: ${display || "не выбран"}`);
    } else {
      parts.push("прокси: автоматический выбор");
    }
  }
  if (data.last_check_at) {
    const status = data.last_check_ok ? "успешно" : "ошибка";
    const route = data.last_check_route
      ? `, маршрут: ${data.last_check_route}`
      : "";
    const ms = data.last_check_ms ? `, ${data.last_check_ms} мс` : "";
    parts.push(
      `последняя проверка: ${fmtDate(data.last_check_at)} — ${status}${route}${ms}`
    );
    if (!data.last_check_ok && data.last_check_error) {
      parts.push(`ошибка: ${data.last_check_error}`);
    }
  } else {
    parts.push("проверка ещё не выполнялась");
  }
  root.textContent = parts.join(" · ");
}

async function loadTelegramProxyEntries(selectedRaw) {
  try {
    const data = await api("/api/settings/proxy");
    renderTelegramProxyOptions(data.entries || [], selectedRaw);
  } catch (error) {
    renderTelegramProxyOptions([], selectedRaw);
  }
}

const TELEGRAM_PROFILE_STATES = {
  ok: { label: "Работает", cls: "ok" },
  disabled: { label: "Отключён", cls: "muted" },
  pending: { label: "Ожидает отправки", cls: "warn" },
  error: { label: "Есть ошибки", cls: "danger" },
  unconfigured: { label: "Не настроен", cls: "warn" },
};

function telegramProfileState(profile) {
  return TELEGRAM_PROFILE_STATES[profile.state] || TELEGRAM_PROFILE_STATES.ok;
}

function renderTelegramProfiles(profiles) {
  const root = $("#telegram-profiles-list");
  if (!root) return;
  if (!profiles.length) {
    root.innerHTML = `<p class="muted">Профилей пока нет. Добавьте первый профиль.</p>`;
    return;
  }
  root.innerHTML = `<div class="telegram-profile-cards">${profiles
    .map((profile) => {
      const state = telegramProfileState(profile);
      const counts = profile.counts || {};
      const check = profile.last_check || {};
      const checkText = check.at
        ? `${check.ok ? "успешно" : "ошибка"}${check.route ? ` · ${check.route}` : ""}`
        : "—";
      const lastError = profile.last_error
        ? `${profile.last_error}${profile.last_error_type ? ` · ${profile.last_error_type}` : ""}`
        : "—";
      return `<article class="telegram-profile-card" data-profile-id="${profile.id}">
        <div class="telegram-profile-head">
          <div>
            <strong>${escapeHtml(profile.name)}</strong>
            <div class="muted">${escapeHtml(profile.chat_id_masked || "—")}</div>
          </div>
          <span class="badge ${state.cls}">${state.label}</span>
        </div>
        <div class="telegram-profile-counters">
          <span>Отправлено <b>${fmt(counts.sent)}</b></span>
          <span>Ожидает <b>${fmt(counts.pending)}</b></span>
          <span>Отправляется <b>${fmt(counts.sending)}</b></span>
          <span>Ошибки <b>${fmt(counts.failed)}</b></span>
          <span>Подавлено <b>${fmt(profile.suppressed)}</b></span>
        </div>
        <div class="telegram-profile-meta">
          <div>Последняя отправка: ${fmtDate(profile.last_sent_at)}</div>
          <div>Последняя проверка: ${escapeHtml(checkText)}</div>
          <div class="cell-ellipsis" title="${escapeHtml(lastError)}">Последняя ошибка: ${fmt(lastError)}</div>
          ${profile.error_hint ? `<div class="muted">${escapeHtml(profile.error_hint)}</div>` : ""}
        </div>
        <div class="actions">
          <button class="btn small secondary" data-profile-action="edit" data-profile-id="${profile.id}">Изменить</button>
          <button class="btn small secondary" data-profile-action="check" data-profile-id="${profile.id}">Проверить</button>
          <button class="btn small secondary" data-profile-action="test" data-profile-id="${profile.id}">Тест</button>
          <button class="btn small secondary" data-profile-action="details" data-profile-id="${profile.id}">Детали</button>
          <button class="btn small danger" data-profile-action="delete" data-profile-id="${profile.id}">Удалить</button>
        </div>
      </article>`;
    })
    .join("")}</div>`;
}

async function loadTelegramProfiles() {
  try {
    const period = $("#telegram-profiles-period")?.value || "";
    const params = new URLSearchParams();
    if (period) {
      const since = new Date(Date.now() - Number(period) * 86400000)
        .toISOString()
        .slice(0, 10);
      params.set("since", since);
    }
    const suffix = params.toString() ? `?${params}` : "";
    const profiles = await api(`/api/telegram/profiles${suffix}`);
    telegramProfilesAll = profiles;
    telegramProfilesCache = profiles.filter((profile) => profile.enabled);
    renderTelegramProfiles(profiles);
    renderTelegramHistoryProfileOptions(profiles);
  } catch (error) {
    const root = $("#telegram-profiles-list");
    if (root) root.innerHTML = `<p class="muted">Не удалось загрузить профили: ${escapeHtml(error.message)}</p>`;
  }
}

function openTelegramProfileForm(profile = null) {
  const form = $("#telegram-profile-form");
  if (!form) return;
  form.classList.remove("hidden");
  $("#telegram-profile-id").value = profile ? profile.id : "";
  $("#telegram-profile-name").value = profile ? profile.name : "";
  $("#telegram-profile-chat-id").value = profile ? profile.chat_id : "";
  $("#telegram-profile-token").value = "";
  $("#telegram-profile-token").placeholder = profile && profile.token_configured
    ? "Сохранён (••••••••)"
    : "Не настроено";
  $("#telegram-profile-enabled").checked = profile ? Boolean(profile.enabled) : true;
  $("#telegram-profile-status").textContent = "";
}

function closeTelegramProfileForm() {
  $("#telegram-profile-form")?.classList.add("hidden");
}

async function saveTelegramProfile(event) {
  event.preventDefault();
  const id = $("#telegram-profile-id").value;
  const token = $("#telegram-profile-token").value.trim();
  const payload = {
    name: $("#telegram-profile-name").value.trim(),
    chat_id: $("#telegram-profile-chat-id").value.trim(),
    enabled: $("#telegram-profile-enabled").checked,
  };
  if (token) payload.bot_token = token;
  try {
    if (id) {
      await api(`/api/telegram/profiles/${id}`, { method: "PUT", body: JSON.stringify(payload) });
    } else {
      await api("/api/telegram/profiles", { method: "POST", body: JSON.stringify(payload) });
    }
    closeTelegramProfileForm();
    await loadTelegramProfiles();
    toast("Профиль сохранён");
  } catch (error) {
    $("#telegram-profile-status").textContent = `Ошибка: ${error.message}`;
  }
}

async function deleteTelegramProfile(profileId) {
  if (!confirm("Удалить профиль? Он будет отвязан от всех поисков.")) return;
  try {
    await api(`/api/telegram/profiles/${profileId}`, { method: "DELETE" });
    await loadTelegramProfiles();
    toast("Профиль удалён");
  } catch (error) {
    toast(error.message, true);
  }
}

async function checkTelegramProfile(profileId) {
  const status = $("#telegram-profile-status");
  if (status) status.textContent = "Проверяю соединение…";
  try {
    const result = await api(`/api/telegram/profiles/${profileId}/check`, { method: "POST" });
    if (status) {
      status.textContent = result.ok
        ? `Подключение успешно: ${result.bot_name || ""} @${result.username || ""} · ${result.route || "direct"} · ${result.elapsed_ms ?? 0} мс`
        : `Ошибка (${result.error_type || "unknown"}): ${result.error || "неизвестная ошибка"}`;
    }
    await loadTelegramProfiles();
  } catch (error) {
    if (status) status.textContent = `Ошибка: ${error.message}`;
  }
}

async function testTelegramProfile(profileId) {
  const status = $("#telegram-profile-status");
  if (status) status.textContent = "Отправляю тестовое сообщение…";
  try {
    const result = await api(`/api/telegram/profiles/${profileId}/test`, { method: "POST" });
    if (status) {
      status.textContent = result.ok
        ? `Тестовое сообщение отправлено (message_id=${result.message_id})`
        : `Ошибка отправки: ${result.error || "неизвестная ошибка"}`;
    }
  } catch (error) {
    if (status) status.textContent = `Ошибка: ${error.message}`;
  }
}

async function loadTelegram() {
  const data = await api("/api/settings/telegram");
  settingsTelegramData = data;
  $("#telegram-bot-name").value = data.bot_name || "";
  $("#telegram-chat-id").value = data.chat_id || "";
  $("#telegram-token").value = "";
  $("#telegram-token").placeholder = data.token_configured ? "Сохранён (••••••••)" : "Не настроено";
  $("#telegram-status").textContent = secretStatusText(
    data.token_status,
    data.token_configured,
    "Токен сохранён (маскирован)",
    "Не настроено"
  );
  $("#telegram-enabled").checked = Boolean(data.enabled);
  $("#telegram-notify-new").checked = Boolean(data.notify_new);
  $("#telegram-notify-price-drop").checked = Boolean(data.notify_price_drop);
  $("#telegram-notify-reserved").checked = Boolean(data.notify_reserved);
  $("#telegram-notify-errors").checked = Boolean(data.notify_errors);
  $("#telegram-notify-429").checked = Boolean(data.notify_429);
  $("#telegram-exclude-reserved").checked = Boolean(data.exclude_reserved);
  $("#telegram-exclude-delivery").checked = Boolean(data.exclude_delivery);
  $("#telegram-proxy-mode").value = data.proxy_mode || "auto";
  $("#telegram-proxy-selection").value = data.proxy_selection || "auto";
  $("#telegram-proxy-require-check").checked = Boolean(data.proxy_require_check);
  await loadTelegramProxyEntries(data.proxy_selected || "");
  renderTelegramTransportStatus(data);
  renderSettingsSummary();
  await loadTelegramProfiles();
  await loadTelegramHistoryFilters();
  await loadTelegramStatus();
  await loadTelegramHistory();
}

async function loadTelegramStatus() {
  const data = await api("/api/telegram/status");
  const q = data.queue;
  $("#telegram-queue").innerHTML = [
    statCard("Ожидают", q.pending),
    statCard("Ожидают AI", q.held ?? 0),
    statCard("Отправлено", q.sent),
    statCard("Ошибок", q.failed),
    statCard("Подавлено фильтрами", q.suppressed ?? 0),
    statCard("Всего", q.total),
  ].join("");
  $("#telegram-last-error").textContent = q.last_error ? `Последняя ошибка: ${q.last_error}` : "";
  $("#telegram-last-filtered").textContent = q.last_filtered
    ? `Последнее подавление AI-фильтром: ${q.last_filtered}`
    : "";
}

function renderTelegramHistoryProfileOptions(profiles) {
  const select = $("#telegram-history-profile");
  if (!select) return;
  const current = select.value;
  select.innerHTML =
    `<option value="">Все</option>` +
    (profiles || [])
      .map(
        (profile) =>
          `<option value="${profile.id}">${escapeHtml(profile.name)}</option>`
      )
      .join("");
  if ([...select.options].some((option) => option.value === current)) {
    select.value = current;
  }
}

async function loadTelegramHistoryFilters() {
  if (!searchesCache.length) {
    try {
      searchesCache = await api("/api/searches");
    } catch (_) {
      searchesCache = [];
    }
  }
  const select = $("#telegram-history-search");
  if (select) {
    const current = select.value;
    select.innerHTML =
      `<option value="">Все</option>` +
      searchesCache
        .map(
          (search) =>
            `<option value="${search.id}">${escapeHtml(search.name)}</option>`
        )
        .join("");
    if ([...select.options].some((option) => option.value === current)) {
      select.value = current;
    }
  }
  renderTelegramHistoryProfileOptions(telegramProfilesAll);
}

function telegramHistoryQuery() {
  const params = new URLSearchParams({ page_size: "50" });
  const add = (key, selector) => {
    const value = $(selector)?.value;
    if (value) params.set(key, value);
  };
  add("profile_id", "#telegram-history-profile");
  add("search_id", "#telegram-history-search");
  add("status", "#telegram-history-status");
  add("event_type", "#telegram-history-event");
  add("since", "#telegram-history-since");
  add("until", "#telegram-history-until");
  return params.toString();
}

function telegramLastAttempt(item) {
  const attempt = item.last_attempt;
  if (!attempt) return "—";
  const parts = [attempt.status || "—"];
  if (attempt.http_status) parts.push(`HTTP ${attempt.http_status}`);
  if (attempt.error_type) parts.push(attempt.error_type);
  if (attempt.route) parts.push(attempt.route);
  if (attempt.attempt) parts.push(`#${attempt.attempt}`);
  return parts.join(" · ");
}

function telegramRetryCell(item) {
  if (item.retryable) {
    return `<button class="btn small secondary" data-retry="${item.id}">Повторить</button>`;
  }
  if (item.status === "failed" && item.filtered) {
    return `<span class="muted">Подавлено фильтром</span>`;
  }
  if (item.status === "failed" && item.permanent_error) {
    return `<span class="muted" title="${escapeHtml(item.error_hint || "")}">Не исправится повтором</span>`;
  }
  if (item.status === "failed") {
    return `<span class="muted" title="${escapeHtml(item.error_hint || "")}">Повтор недоступен</span>`;
  }
  return "";
}

async function loadTelegramHistory() {
  const data = await api(`/api/telegram/history?${telegramHistoryQuery()}`);
  $("#telegram-history-table").innerHTML = data.items.map((item) => {
    const text = item.payload?.text || "";
    const objectName = historyObject(item);
    const preview = historyPreview(text);
    const lastAttempt = telegramLastAttempt(item);
    return `
      <tr>
        <td>${item.id}</td>
        <td>${fmtDate(item.created_at)}</td>
        <td>${escapeHtml(item.profile_name || "—")}</td>
        <td>${escapeHtml(item.search_name || "—")}</td>
        <td>${fmt(item.event_type)}</td>
        <td class="cell-ellipsis history-object" title="${escapeHtml(objectName)}">${fmt(objectName)}</td>
        <td>${telegramStatusBadge(item.filtered ? "filtered" : item.status)}</td>
        <td>${fmt(item.attempts)}</td>
        <td class="cell-ellipsis history-last-attempt" title="${escapeHtml(lastAttempt)}">${fmt(lastAttempt)}</td>
        <td class="cell-ellipsis history-error" title="${escapeHtml(item.last_error || "")}">${fmt(item.last_error)}</td>
        <td class="history-text"><details><summary title="${escapeHtml(text)}">${escapeHtml(preview)}</summary><pre class="log">${escapeHtml(text)}</pre></details></td>
        <td class="actions">${telegramRetryCell(item)} <button class="btn small secondary" data-attempts="${item.id}">Детали</button></td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="12" class="muted">История пуста</td></tr>`;
  $$("#telegram-history-table button[data-retry]").forEach((button) => {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await api(`/api/telegram/outbox/${button.dataset.retry}/retry`, { method: "POST" });
        await loadTelegramStatus();
        await loadTelegramProfiles();
        await loadTelegramHistory();
        toast("Уведомление возвращено в очередь");
      } catch (error) {
        toast(error.message, true);
        button.disabled = false;
      }
    });
  });
  $$("#telegram-history-table button[data-attempts]").forEach((button) => {
    button.addEventListener("click", () =>
      showTelegramAttempts(button.dataset.attempts)
    );
  });
}

async function showTelegramAttempts(outboxId) {
  const modal = $("#telegram-attempts-modal");
  const body = $("#telegram-attempts-body");
  if (!modal || !body) return;
  body.innerHTML = `<p class="muted">Загрузка…</p>`;
  modal.classList.remove("hidden");
  try {
    const items = await api(`/api/telegram/outbox/${outboxId}/history`);
    body.innerHTML = items.length
      ? `<div class="table-wrap"><table class="telegram-attempts-table"><thead><tr><th>#</th><th>Время</th><th>Статус</th><th>HTTP</th><th>Тип</th><th>Маршрут</th><th>мс</th><th>Ошибка</th></tr></thead><tbody>${items
          .map(
            (item) => `<tr><td>${fmt(item.attempt)}</td><td>${fmtDate(item.attempted_at)}</td><td>${fmt(item.status)}</td><td>${fmt(item.http_status)}</td><td>${fmt(item.error_type)}</td><td>${fmt(item.route)}</td><td>${fmt(item.elapsed_ms)}</td><td class="cell-ellipsis" title="${escapeHtml(item.error || "")}">${fmt(item.error)}</td></tr>`
          )
          .join("")}</tbody></table></div>`
      : `<p class="muted">Попыток пока нет.</p>`;
  } catch (error) {
    body.innerHTML = `<p class="muted">Не удалось загрузить попытки: ${escapeHtml(error.message)}</p>`;
  }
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
    proxy_mode: $("#telegram-proxy-mode").value,
    proxy_selection: $("#telegram-proxy-selection").value,
    proxy_selected: $("#telegram-proxy-selected").value || "",
    proxy_require_check: $("#telegram-proxy-require-check").checked,
  };
  try {
    await api("/api/settings/telegram", { method: "PUT", body: JSON.stringify(payload) });
    await loadTelegram();
    toast("Настройки Telegram сохранены");
  } catch (error) {
    toast(error.message, true);
  }
}

function telegramCheckText(result) {
  if (result.ok) {
    const parts = [
      `Подключение успешно: ${result.bot_name || ""} @${result.username || ""}`.trim(),
    ];
    parts.push(
      `режим: ${TELEGRAM_PROXY_MODE_LABELS[result.mode] || result.mode || "—"}`
    );
    if (result.route) parts.push(`маршрут: ${result.route}`);
    if (result.elapsed_ms != null) parts.push(`${result.elapsed_ms} мс`);
    return parts.join(" · ");
  }
  const type = result.error_type ? ` (${result.error_type})` : "";
  return `Ошибка${type}: ${result.error || "неизвестная ошибка"}`;
}

async function checkTelegram() {
  const button = $("#telegram-check");
  const root = $("#telegram-connection");
  if (button) button.disabled = true;
  if (root) root.textContent = "Проверяю соединение…";
  try {
    const result = await api("/api/telegram/check", { method: "POST" });
    if (root) root.textContent = telegramCheckText(result);
    if (settingsTelegramData) {
      renderTelegramTransportStatus({
        ...settingsTelegramData,
        last_check_at: result.last_check_at || "",
        last_check_ok: Boolean(result.ok),
        last_check_error: result.error || "",
        last_check_route: result.route || "",
        last_check_ms: result.elapsed_ms || 0,
      });
    }
  } catch (error) {
    if (root) root.textContent = `Ошибка: ${error.message}`;
  } finally {
    if (button) button.disabled = false;
  }
}

async function testTelegram() {
  const button = $("#telegram-test");
  const root = $("#telegram-connection");
  if (button) button.disabled = true;
  if (root) root.textContent = "Отправляю тестовое сообщение…";
  try {
    const result = await api("/api/telegram/test", { method: "POST" });
    if (!root) return;
    if (result.ok) {
      const parts = [
        `Тестовое сообщение отправлено (message_id=${result.message_id})`,
      ];
      if (result.route) parts.push(`маршрут: ${result.route}`);
      if (result.elapsed_ms != null) parts.push(`${result.elapsed_ms} мс`);
      root.textContent = parts.join(" · ");
    } else {
      const type = result.error_type ? ` (${result.error_type})` : "";
      root.textContent = `Ошибка отправки${type}: ${result.error}`;
    }
  } catch (error) {
    if (root) root.textContent = `Ошибка: ${error.message}`;
  } finally {
    if (button) button.disabled = false;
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

function aiPayload() {
  return {
    provider_name: $("#ai-provider-name").value.trim(),
    base_url: $("#ai-base-url").value.trim(),
    model: $("#ai-model").value.trim(),
    temperature: Number($("#ai-temperature").value || 0.1),
    max_tokens: Number($("#ai-max-tokens").value || 4096),
    timeout_seconds: Number($("#ai-timeout").value || 120),
    api_key: $("#ai-api-key").value.trim() || null,
    clear_api_key: false,
  };
}

async function loadAI() {
  const data = await api("/api/settings/ai");
  settingsAIData = data;
  $("#ai-provider-name").value = data.provider_name || "";
  $("#ai-base-url").value = data.base_url || "";
  $("#ai-model").value = data.model || "";
  $("#ai-temperature").value = data.temperature ?? 0.1;
  $("#ai-max-tokens").value = data.max_tokens ?? 4096;
  $("#ai-timeout").value = data.timeout_seconds ?? 120;
  $("#ai-api-key").value = "";
  $("#ai-api-key").placeholder = data.api_key_configured
    ? "Сохранён (не отображается)"
    : "Не настроено";
  $("#ai-status").textContent = secretStatusText(
    data.api_key_status,
    data.api_key_configured,
    "API Key сохранён",
    "API Key не настроен"
  );
  $("#ai-connection").textContent = "";
  $("#ai-models-status").textContent = "";
  renderSettingsSummary();
}

async function saveAISettings() {
  const data = await api("/api/settings/ai", {
    method: "PUT",
    body: JSON.stringify(aiPayload()),
  });
  settingsAIData = data;
  $("#ai-api-key").value = "";
  $("#ai-api-key").placeholder = data.api_key_configured
    ? "Сохранён (не отображается)"
    : "Не настроено";
  $("#ai-status").textContent = secretStatusText(
    data.api_key_status,
    data.api_key_configured,
    "API Key сохранён",
    "API Key не настроен"
  );
  renderSettingsSummary();
  return data;
}

function renderAIAutoStatus(data) {
  const el = $("#ai-auto-status");
  if (!el) return;
  const parts = [
    data.enabled ? "Автоматический анализ включён" : "Автоматический анализ выключен",
    `за цикл: ${data.max_per_cycle ?? 5}`,
    `таймаут: ${data.timeout_seconds ?? 120} с`,
    `ожидает анализа: ${data.pending ?? 0}`,
  ];
  if (data.last_run_at) parts.push(`последний запуск: ${fmtDate(data.last_run_at)}`);
  el.textContent = parts.join(" · ");
}

async function loadAIAuto() {
  const data = await api("/api/settings/ai/auto");
  $("#ai-auto-enabled").checked = Boolean(data.enabled);
  $("#ai-auto-max-per-cycle").value = data.max_per_cycle ?? 5;
  $("#ai-auto-timeout").value = data.timeout_seconds ?? 120;
  renderAIAutoStatus(data);
}

async function saveAIAuto(event) {
  event.preventDefault();
  try {
    const data = await api("/api/settings/ai/auto", {
      method: "PUT",
      body: JSON.stringify({
        enabled: $("#ai-auto-enabled").checked,
        max_per_cycle: Number($("#ai-auto-max-per-cycle").value || 5),
        timeout_seconds: Number($("#ai-auto-timeout").value || 120),
      }),
    });
    renderAIAutoStatus(data);
    toast("Настройки автоматического анализа сохранены");
  } catch (error) {
    toast(error.message, true);
  }
}

async function saveAI(event) {
  event.preventDefault();
  try {
    await saveAISettings();
    toast("Настройки AI-провайдера сохранены");
  } catch (error) {
    toast(error.message, true);
  }
}

async function checkAI() {
  try {
    await saveAISettings();
    $("#ai-connection").textContent = "Проверка подключения…";
    const result = await api("/api/settings/ai/check", { method: "POST" });
    if (result.ok) {
      const method = result.method === "models" ? "через /models" : "тестовым запросом";
      $("#ai-connection").textContent = `Подключение успешно (${method}); модель: ${result.model || "—"}`;
    } else {
      $("#ai-connection").textContent = `Ошибка (${result.error_code}): ${result.error}`;
    }
  } catch (error) {
    $("#ai-connection").textContent = `Ошибка: ${error.message}`;
  }
}

async function loadAIModels() {
  try {
    await saveAISettings();
    $("#ai-models-status").textContent = "Загрузка моделей…";
    const result = await api("/api/settings/ai/models");
    if (!result.ok) {
      $("#ai-models-status").textContent = `Список моделей недоступен (${result.error_code}): ${result.error}. Укажите модель вручную.`;
      return;
    }
    $("#ai-model-options").innerHTML = result.models
      .map((model) => `<option value="${escapeHtml(model)}"></option>`)
      .join("");
    $("#ai-models-status").textContent = result.models.length
      ? `Получено моделей: ${result.models.length}. Начните вводить название модели.`
      : "Сервер вернул пустой список моделей. Укажите модель вручную.";
  } catch (error) {
    $("#ai-models-status").textContent = `Ошибка: ${error.message}`;
  }
}

async function clearAIKey() {
  if (!confirm("Удалить сохранённый API Key AI-провайдера?")) return;
  try {
    const data = await api("/api/settings/ai/key", { method: "DELETE" });
    $("#ai-api-key").value = "";
    $("#ai-api-key").placeholder = data.api_key_configured
      ? "Сохранён (не отображается)"
      : "Не настроено";
    $("#ai-status").textContent = secretStatusText(
      data.api_key_status,
      data.api_key_configured,
      "API Key сохранён",
      "API Key не настроен"
    );
    toast("API Key удалён");
  } catch (error) {
    toast(error.message, true);
  }
}

function toggleAIKey() {
  const input = $("#ai-api-key");
  input.type = input.type === "password" ? "text" : "password";
  $("#toggle-ai-key").textContent = input.type === "password" ? "Показать" : "Скрыть";
}

async function loadAIProfiles() {
  aiProfilesCache = await api("/api/ai/profiles");
  const total = aiProfilesCache.length;
  const used = aiProfilesCache.filter(
    (p) => Number(p.usage_count || 0) > 0
  ).length;
  const enabled = aiProfilesCache.filter((p) => p.enabled).length;
  const setText = (selector, value) => {
    const el = $(selector);
    if (el) el.textContent = String(value ?? "—");
  };
  setText("#ai-profiles-total", total);
  setText("#ai-profiles-used", used);
  setText("#ai-profiles-enabled", enabled);
  setText("#ai-profiles-disabled", total - enabled);

  const root = $("#ai-profiles-table");
  if (root) {
    root.innerHTML = aiProfilesCache.map((p) => `
      <article class="ai-profile-card">
        <div class="ai-profile-head">
          <div>
            <h3>${fmt(p.name)}</h3>
            <div class="muted">#${p.id} · версия ${p.version}</div>
          </div>
          <span class="badge ${p.enabled ? "ok" : "unknown"}">${p.enabled ? "вкл" : "выкл"}</span>
        </div>
        <p class="ai-profile-description">${fmt(p.description || "Без описания")}</p>
        <div class="ai-profile-meta">
          <span>Поисков: ${p.usage_count ?? 0}</span>
          <span>Обновлён: ${fmtDate(p.updated_at)}</span>
        </div>
        <div class="ai-profile-actions">
          <button class="btn small secondary" data-ai-action="edit" data-id="${p.id}" title="Изменить" aria-label="Изменить">Изменить</button>
          <button class="btn small secondary" data-ai-action="toggle" data-id="${p.id}" title="${p.enabled ? "Отключить" : "Включить"}" aria-label="${p.enabled ? "Отключить" : "Включить"}">${p.enabled ? "Отключить" : "Включить"}</button>
          <button class="btn small" data-ai-action="test" data-id="${p.id}" title="Тест" aria-label="Тест">Тест</button>
          <button class="btn small danger" data-ai-action="delete" data-id="${p.id}" title="Удалить" aria-label="Удалить">Удалить</button>
        </div>
      </article>
    `).join("") || `<div class="listings-empty">Профилей пока нет</div>`;
  }
  populateSearchAIProfiles();
}

async function loadAIProviderState() {
  const el = $("#ai-provider-state");
  if (!el) return;
  try {
    const data = await api("/api/settings/ai");
    const configured = Boolean(data.base_url && data.model);
    el.innerHTML = `
      <div class="ai-provider-head">
        <span class="subsystem-icon">${icon("sparkles")}</span>
        <div>
          <h3>AI-провайдер</h3>
          <p class="muted">${configured ? "Настроен" : "Не настроен"}</p>
        </div>
        <span class="badge ${configured ? "ok" : "unknown"}">${configured ? "готов" : "не настроен"}</span>
      </div>
      <div class="ai-provider-grid">
        <div><span class="label">Провайдер</span><span class="value">${fmt(data.provider_name || "—")}</span></div>
        <div><span class="label">Модель</span><span class="value">${fmt(data.model || "—")}</span></div>
        <div><span class="label">Endpoint</span><span class="value">${fmt(data.base_url || "—")}</span></div>
        <div><span class="label">API-ключ</span><span class="value">${data.api_key_configured ? "настроен" : "не настроен"}</span></div>
      </div>
      ${configured ? "" : `<p class="muted">Укажите Base URL и Model в разделе «Настройки» → «AI-провайдер».</p>`}
    `;
  } catch (error) {
    el.innerHTML = `<p class="muted">Не удалось получить состояние AI-провайдера: ${escapeHtml(error.message)}</p>`;
  }
}

async function loadAIStats() {
  const root = $("#ai-stats");
  if (!root) return;
  try {
    const data = await api("/api/ai/stats");
    const verdicts = data.by_verdict || {};
    const auto = data.auto || {};
    root.innerHTML = [
      statCard("Проанализировано", data.total_analyzed ?? 0),
      statCard("Средний score", data.average_score ?? "—"),
      statCard("Без анализа", data.unanalyzed ?? 0),
      statCard("Авто-анализ", auto.enabled ? "включён" : "выключен"),
      statCard("Авто проанализировано", auto.analyzed_total ?? 0),
      statCard("Ожидает анализа", auto.pending ?? 0),
      statCard("Ошибок авто", auto.errors_total ?? 0),
      statCard("priority", verdicts.priority ?? 0),
      statCard("interesting", verdicts.interesting ?? 0),
      statCard("questionable", verdicts.questionable ?? 0),
      statCard("uninteresting", verdicts.uninteresting ?? 0),
      statCard("insufficient_data", verdicts.insufficient_data ?? 0),
    ].join("");
    if (auto.last_error) {
      root.innerHTML += `<p class="muted">Последняя ошибка авто-анализа: ${escapeHtml(auto.last_error)}</p>`;
    }
  } catch (error) {
    root.innerHTML = `<p class="muted">Не удалось получить AI-статистику: ${escapeHtml(error.message)}</p>`;
  }
}

function openAIProfileModal(profile = null) {
  $("#ai-profile-modal").classList.remove("hidden");
  $("#ai-profile-modal-title").textContent = profile ? "Изменить AI-профиль" : "Новый AI-профиль";
  $("#ai-profile-id").value = profile ? profile.id : "";
  $("#ai-profile-name").value = profile ? profile.name : "";
  $("#ai-profile-description").value = profile ? profile.description || "" : "";
  $("#ai-profile-prompt").value = profile ? profile.prompt : "";
  $("#ai-profile-enabled").checked = profile ? Boolean(profile.enabled) : true;
}

function closeAIProfileModal() {
  $("#ai-profile-modal").classList.add("hidden");
}

async function submitAIProfileForm(event) {
  event.preventDefault();
  const id = $("#ai-profile-id").value;
  const payload = {
    name: $("#ai-profile-name").value.trim(),
    description: $("#ai-profile-description").value.trim(),
    prompt: $("#ai-profile-prompt").value.trim(),
    enabled: $("#ai-profile-enabled").checked,
  };
  try {
    if (id) {
      await api(`/api/ai/profiles/${id}`, { method: "PUT", body: JSON.stringify(payload) });
    } else {
      await api("/api/ai/profiles", { method: "POST", body: JSON.stringify(payload) });
    }
    closeAIProfileModal();
    await loadAIProfiles();
    toast("AI-профиль сохранён");
  } catch (error) {
    toast(error.message, true);
  }
}

async function deleteAIProfile(profile) {
  const usage = Number(profile.usage_count || 0);
  let detach = false;
  if (usage > 0) {
    if (!confirm(`Профиль «${profile.name}» используется ${usage} поисками. Отвязать профиль от поисков и удалить?`)) return;
    detach = true;
  } else if (!confirm(`Удалить AI-профиль «${profile.name}»?`)) {
    return;
  }
  try {
    await api(`/api/ai/profiles/${profile.id}${detach ? "?detach_searches=true" : ""}`, { method: "DELETE" });
    await loadAIProfiles();
    toast("AI-профиль удалён");
  } catch (error) {
    toast(error.message, true);
  }
}

async function handleAIProfileAction(event) {
  const button = event.target.closest("button[data-ai-action]");
  if (!button) return;
  const id = Number(button.dataset.id);
  const action = button.dataset.aiAction;
  const profile = aiProfilesCache.find((p) => p.id === id);
  if (!profile) return;
  try {
    if (action === "edit") {
      openAIProfileModal(profile);
    } else if (action === "toggle") {
      await api(`/api/ai/profiles/${id}/${profile.enabled ? "disable" : "enable"}`, { method: "POST" });
      await loadAIProfiles();
      toast(profile.enabled ? "AI-профиль отключён" : "AI-профиль включён");
    } else if (action === "test") {
      await openAITestModal(profile);
    } else if (action === "delete") {
      await deleteAIProfile(profile);
    }
  } catch (error) {
    toast(error.message, true);
  }
}

async function openAITestModal(profile) {
  $("#ai-test-modal").classList.remove("hidden");
  $("#ai-test-modal").dataset.profileId = profile.id;
  $("#ai-test-profile").textContent = `Профиль: ${profile.name} (версия ${profile.version})`;
  $("#ai-test-status").textContent = "";
  $("#ai-test-result").classList.add("hidden");
  $("#ai-test-result").innerHTML = "";
  try {
    const data = await api("/api/listings?page_size=100&sort=first_seen_desc");
    $("#ai-test-listing").innerHTML = data.items.map(
      (x) => `<option value="${escapeHtml(x.avito_id)}">${escapeHtml(x.avito_id)} — ${escapeHtml(x.title || "")}</option>`
    ).join("") || `<option value="">Нет объявлений</option>`;
  } catch (error) {
    $("#ai-test-status").textContent = `Не удалось загрузить объявления: ${error.message}`;
  }
}

function closeAITestModal() {
  $("#ai-test-modal").classList.add("hidden");
}

function renderAIList(title, items) {
  if (!items || !items.length) return "";
  return `<div class="ai-result-section"><h3>${escapeHtml(title)}</h3><ul>${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul></div>`;
}

function renderAITestResult(data) {
  const status = $("#ai-test-status");
  const root = $("#ai-test-result");
  if (!data.ok) {
    status.textContent = `Ошибка (${data.error_code || "unknown"}): ${data.error || "неизвестная ошибка"}`;
    root.classList.add("hidden");
    root.innerHTML = "";
    return;
  }
  const result = data.result || {};
  status.textContent = `JSON валиден, схема ${result.schema_version || "—"}.`;
  root.innerHTML = `
    <div class="ai-result-grid">
      <div class="item"><div class="label">Профиль</div><div class="value">${escapeHtml(data.profile?.name || "—")} v${escapeHtml(data.profile?.version ?? "—")}</div></div>
      <div class="item"><div class="label">Объявление</div><div class="value">${escapeHtml(data.listing?.avito_id || "—")}</div></div>
      <div class="item"><div class="label">Score</div><div class="value">${escapeHtml(result.score ?? "—")}</div></div>
      <div class="item"><div class="label">Verdict</div><div class="value">${escapeHtml(result.verdict || "—")}</div></div>
      <div class="item"><div class="label">Confidence</div><div class="value">${escapeHtml(result.confidence || "—")}</div></div>
      <div class="item"><div class="label">Модель</div><div class="value">${escapeHtml(data.model || "—")}</div></div>
    </div>
    <div class="ai-result-section"><h3>Заключение</h3><p>${escapeHtml(result.summary || "—")}</p></div>
    ${renderAIList("Положительные факторы", result.positive_factors)}
    ${renderAIList("Отрицательные факторы", result.negative_factors)}
    ${renderAIList("Неизвестные факторы", result.unknown_factors)}
    ${renderAIList("Риски", result.risks)}
    ${renderAIList("Evidence", result.evidence)}
    <div class="ai-result-section"><h3>Рекомендация</h3><p>${escapeHtml(result.recommendation || "—")}</p></div>
    <details><summary>JSON результата</summary><pre class="ai-json">${escapeHtml(JSON.stringify(result, null, 2))}</pre></details>
    <details><summary>Сырой ответ AI</summary><pre class="ai-json">${escapeHtml(data.raw_content || "")}</pre></details>
  `;
  root.classList.remove("hidden");
}

async function runAITest() {
  const profileId = $("#ai-test-modal").dataset.profileId;
  const avitoId = $("#ai-test-listing").value;
  const status = $("#ai-test-status");
  if (!avitoId) {
    status.textContent = "Выберите объявление для теста.";
    return;
  }
  const button = $("#ai-test-run");
  button.disabled = true;
  status.textContent = "Запрос к AI-провайдеру…";
  try {
    const data = await api(`/api/ai/profiles/${profileId}/test`, {
      method: "POST",
      body: JSON.stringify({ avito_id: avitoId }),
    });
    renderAITestResult(data);
  } catch (error) {
    status.textContent = `Ошибка: ${error.message}`;
  } finally {
    button.disabled = false;
  }
}

async function loadBackupEvents() {
  const root = $("#backup-events");
  if (!root) return;
  try {
    const data = await api("/api/backup/events");
    const items = data.items || [];
    if (!items.length) {
      root.innerHTML = `<p class="muted">Операций пока нет.</p>`;
      return;
    }
    root.innerHTML = `<div class="table-wrap"><table><thead><tr><th>Время</th><th>Операция</th><th>Результат</th><th>Размер</th><th>Ошибка</th></tr></thead><tbody>${items
      .map(
        (item) =>
          `<tr><td>${fmtDate(item.created_at)}</td><td>${fmt(item.operation)}</td><td>${fmt(item.result)}</td><td>${item.archive_size ? escapeHtml(formatBytes(item.archive_size)) : "—"}</td><td>${fmt(item.error)}</td></tr>`
      )
      .join("")}</tbody></table></div>`;
  } catch (error) {
    root.innerHTML = `<p class="muted">Не удалось загрузить журнал: ${escapeHtml(error.message)}</p>`;
  }
}

async function exportBackup() {
  const button = $("#backup-export-button");
  const status = $("#backup-export-status");
  const password = $("#backup-export-password").value;
  const confirmation = $("#backup-export-password-confirm").value;
  if (password !== confirmation) {
    toast("Пароли не совпадают", true);
    return;
  }
  if (password && password.length < 8) {
    toast("Пароль архива должен быть не короче 8 символов", true);
    return;
  }
  if (
    !password &&
    !window.confirm(
      "Пароль не задан: секреты (Telegram, AI, прокси) не попадут в архив. Продолжить?"
    )
  ) {
    return;
  }
  if (button) button.disabled = true;
  if (status) status.textContent = "Создаю архив…";
  try {
    const response = await fetch("/api/backup/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP ${response.status}`);
    }
    const blob = await response.blob();
    const disposition = response.headers.get("Content-Disposition") || "";
    const match = disposition.match(/filename="?([^";]+)"?/);
    const filename = match ? match[1] : "avito-hunter-backup.zip";
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    if (status) status.textContent = `Архив создан: ${formatBytes(blob.size)}.`;
    await loadBackupEvents();
  } catch (error) {
    if (status) status.textContent = `Ошибка: ${error.message}`;
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

function renderBackupPreview(preview) {
  const root = $("#backup-preview");
  if (!root) return;
  const yes = (value) => (value ? "есть" : "нет");
  root.innerHTML = `
    <div class="detail-grid">
      <div class="item"><div class="label">Создан</div>${fmtDate(preview.created_at)}</div>
      <div class="item"><div class="label">Версия</div>${fmt(preview.app_version)}</div>
      <div class="item"><div class="label">Схема БД</div>${fmt(preview.database_schema_version)}</div>
      <div class="item"><div class="label">Размер</div>${escapeHtml(formatBytes(preview.archive_size))}</div>
      <div class="item"><div class="label">Поиски</div>${fmt(preview.search_queries)}</div>
      <div class="item"><div class="label">Объявления</div>${fmt(preview.listings)}</div>
      <div class="item"><div class="label">AI-анализы</div>${fmt(preview.ai_analyses)}</div>
      <div class="item"><div class="label">AI-настройки</div>${yes(preview.has_ai_settings)}</div>
      <div class="item"><div class="label">Telegram</div>${yes(preview.has_telegram_settings)}</div>
      <div class="item"><div class="label">Прокси</div>${yes(preview.has_proxy_settings)}</div>
      <div class="item"><div class="label">Секреты</div>${preview.encrypted_secrets ? "зашифрованы" : "нет"}</div>
    </div>`;
}

async function inspectBackup() {
  const fileInput = $("#backup-import-file");
  const status = $("#backup-import-status");
  const button = $("#backup-inspect-button");
  const file = fileInput?.files?.[0];
  if (!file) {
    toast("Выберите ZIP-архив", true);
    return;
  }
  const form = new FormData();
  form.append("file", file);
  form.append("password", $("#backup-import-password").value);
  if (button) button.disabled = true;
  if (status) status.textContent = "Проверяю архив…";
  try {
    const response = await fetch("/api/backup/inspect", {
      method: "POST",
      body: form,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
    renderBackupPreview(data);
    if (status) {
      status.textContent =
        "Архив корректен. Проверьте состав и подтвердите восстановление.";
    }
    const importButton = $("#backup-import-button");
    if (importButton) importButton.disabled = false;
  } catch (error) {
    if (status) status.textContent = `Ошибка: ${error.message}`;
    const importButton = $("#backup-import-button");
    if (importButton) importButton.disabled = true;
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

async function importBackup() {
  const fileInput = $("#backup-import-file");
  const status = $("#backup-import-status");
  const button = $("#backup-import-button");
  const file = fileInput?.files?.[0];
  if (!file) {
    toast("Выберите ZIP-архив", true);
    return;
  }
  if (
    !window.confirm(
      "Импорт заменит текущие поисковые запросы, объявления, историю, AI-настройки и другие данные содержимым резервной копии. Текущая установка будет автоматически сохранена в резервную копию. Продолжить?"
    )
  ) {
    return;
  }
  const form = new FormData();
  form.append("file", file);
  form.append("password", $("#backup-import-password").value);
  form.append("confirm", "yes");
  if (button) button.disabled = true;
  if (status) {
    status.textContent =
      "Восстанавливаю… Это может занять до нескольких минут.";
  }
  try {
    const response = await fetch("/api/backup/import", {
      method: "POST",
      body: form,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
    if (status) {
      status.textContent = "Восстановление завершено. Обновите страницу.";
    }
    toast("Установка восстановлена");
    await loadBackupEvents();
  } catch (error) {
    if (status) status.textContent = `Ошибка: ${error.message}`;
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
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
      ? `Накоплено записей: ${total}. Объявления: ${counts.listings ?? 0}, история цен: ${counts.price_history ?? 0}, история статусов: ${counts.listing_status_history ?? 0}, связи: ${counts.listing_searches ?? 0}, запуски: ${counts.scan_history ?? 0}, AI-анализы: ${counts.ai_analyses ?? 0}, Telegram: ${(counts.telegram_outbox ?? 0) + (counts.telegram_delivery_history ?? 0) + (counts.telegram_suppressed_events ?? 0)}.`
      : `Очистка недоступна: ${data.reason || "не удалось подтвердить отсутствие активного сбора"}.`;
    const button = $("#db-cleanup");
    if (button) button.disabled = !data.can_cleanup;
    const lastBackup = $("#maintenance-last-backup");
    if (lastBackup) {
      lastBackup.textContent = data.last_backup
        ? `Последняя резервная копия: ${data.last_backup}`
        : "Резервных копий пока нет.";
    }
    renderStorageState(data.storage_state);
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
    ai_analyses: "AI-анализы",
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

function renderStorageState(state) {
  const root = $("#storage-state");
  if (!root) return;
  const s = state || {};
  root.innerHTML = [
    statCard("scheduler.log", formatBytes(s.scheduler_log_bytes)),
    statCard("scheduler_collector.log", formatBytes(s.collector_log_bytes)),
    statCard("Архивных логов", s.log_archive_count ?? 0),
    statCard("results/", `${formatBytes(s.results_bytes)} · ${s.results_files ?? 0} файлов`),
    statCard("backups/", `${formatBytes(s.backups_bytes)} · ${s.backups_count ?? 0} копий`),
    statCard("Корректных копий", s.backups_valid ?? 0),
  ].join("");
  const last = $("#storage-last-maintenance");
  if (last) {
    last.textContent = s.last_maintenance_at
      ? `Последнее обслуживание: ${fmtDate(s.last_maintenance_at)}`
      : "Обслуживание ещё не выполнялось.";
  }
}

async function loadStorageSettings() {
  const status = $("#storage-status");
  try {
    const data = await api("/api/settings/storage");
    $("#storage-log-mb").value = Math.round((data.log_max_bytes ?? 5242880) / 1024 / 1024);
    $("#storage-log-count").value = data.log_backup_count ?? 5;
    $("#storage-results-days").value = data.results_retention_days ?? 7;
    $("#storage-results-gb").value = ((data.results_max_bytes ?? 5368709120) / 1024 ** 3).toFixed(1);
    $("#storage-backups-days").value = data.backups_retention_days ?? 30;
    $("#storage-backups-keep").value = data.backups_keep_last ?? 3;
    if (status) status.textContent = "Настройки загружены.";
  } catch (error) {
    if (status) status.textContent = `Не удалось загрузить настройки: ${error.message}`;
  }
}

function storageValue(selector, label, { required = false, min = 0 } = {}) {
  const input = $(selector);
  const raw = input ? input.value.trim() : "";
  if (!raw) {
    if (required) throw new Error(`Укажите «${label}»`);
    return undefined;
  }
  const value = Number(raw);
  if (!Number.isFinite(value) || value < min) {
    throw new Error(`Некорректное значение «${label}»`);
  }
  return value;
}

async function saveStorageSettings(event) {
  event.preventDefault();
  const button = event.target.querySelector("button[type=submit]");
  const status = $("#storage-status");
  if (button) button.disabled = true;
  try {
    const payload = {};
    const logMb = storageValue("#storage-log-mb", "Размер лог-файла", {
      required: true,
      min: 1,
    });
    payload.log_max_bytes = Math.round(logMb * 1024 * 1024);
    payload.log_backup_count = storageValue(
      "#storage-log-count",
      "Архивных лог-файлов",
      { required: true, min: 1 }
    );
    const resultsDays = storageValue(
      "#storage-results-days",
      "Хранить results/, дней",
      { min: 1 }
    );
    if (resultsDays !== undefined) payload.results_retention_days = resultsDays;
    const resultsGb = storageValue(
      "#storage-results-gb",
      "Максимум results/, ГБ",
      { min: 0.1 }
    );
    if (resultsGb !== undefined) {
      payload.results_max_bytes = Math.round(resultsGb * 1024 ** 3);
    }
    const backupsDays = storageValue(
      "#storage-backups-days",
      "Хранить резервные копии, дней",
      { min: 1 }
    );
    if (backupsDays !== undefined) {
      payload.backups_retention_days = backupsDays;
    }
    payload.backups_keep_last = storageValue(
      "#storage-backups-keep",
      "Минимум корректных копий",
      { required: true, min: 1 }
    );
    const data = await api("/api/settings/storage", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    if (status) status.textContent = "Настройки сохранены.";
    toast("Настройки хранения сохранены");
    await loadMaintenance();
    return data;
  } catch (error) {
    if (status) status.textContent = `Ошибка: ${error.message}`;
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

function openStoragePruneModal() {
  $("#storage-prune-modal")?.classList.remove("hidden");
}

function closeStoragePruneModal() {
  $("#storage-prune-modal")?.classList.add("hidden");
}

function renderStorageResult(result) {
  const root = $("#storage-result");
  if (!root) return;
  const results = result.results || {};
  const backups = result.backups || {};
  const errors = [...(results.errors || []), ...(backups.errors || [])];
  root.innerHTML = `
    <h3>Результат обслуживания</h3>
    <p>Удалено файлов результатов: <strong>${escapeHtml(results.deleted ?? 0)}</strong>, освобождено ${escapeHtml(formatBytes(results.freed_bytes))}.</p>
    <p>Удалено резервных копий: <strong>${escapeHtml(backups.deleted ?? 0)}</strong>, освобождено ${escapeHtml(formatBytes(backups.freed_bytes))}.</p>
    ${errors.length
      ? `<p class="muted">Ошибки: ${escapeHtml(errors.join("; "))}</p>`
      : `<p class="muted">Ошибок нет.</p>`}
  `;
  root.classList.remove("hidden");
}

async function runStorageMaintenance() {
  const button = $("#storage-prune-confirm");
  if (button) button.disabled = true;
  try {
    const result = await api("/api/maintenance/prune", { method: "POST" });
    closeStoragePruneModal();
    renderStorageResult(result);
    await loadMaintenance();
    toast("Обслуживание выполнено");
  } catch (error) {
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

function updateBrowserUaFields() {
  const override = $("#browser-ua-override")?.checked;
  const fields = $("#browser-ua-fields");
  if (fields) fields.classList.toggle("hidden", !override);
  const preset = $("#browser-ua-preset")?.value || "standard";
  const customRow = $("#browser-ua-custom-row");
  if (customRow) customRow.classList.toggle("hidden", preset !== "custom");
}

async function loadBrowserSettings() {
  const status = $("#browser-status");
  try {
    const data = await api("/api/settings/browser");
    $("#browser-ua-override").checked = Boolean(data.ua_override);
    $("#browser-visible").checked = Boolean(data.visible);
    $("#browser-captcha-pause").value = Number(data.captcha_pause_minutes || 0);
    $("#browser-super-debug").checked = Boolean(data.super_debug_enabled);
    const ua = data.user_agent || "";
    $("#browser-ua-preset").value = ua ? "custom" : "standard";
    $("#browser-ua-value").value = ua;
    updateBrowserUaFields();
    if (status) status.textContent = "Настройки загружены.";
    await loadBrowserDiagnostics();
  } catch (error) {
    if (status) status.textContent = `Не удалось загрузить настройки: ${error.message}`;
  }
}

let extensionsCatalog = null;
let extensionsInstalled = [];
let extensionsOperations = [];
let extensionsSettings = null;
let extensionsTab = "catalog";

function extensionCompatibilityText(item) {
  const compatibility = item?.compatibility || {};
  if (compatibility.compatible) return "совместимо";
  return (compatibility.reasons || []).join("; ") || "несовместимо";
}

function extensionSignatureText(item) {
  if (item?.signature_valid === true) return "подпись OK";
  if (item?.signature_valid === false) return "подпись неверна";
  return "—";
}

function extensionInstalledFor(extensionId) {
  return extensionsInstalled.find(
    (item) => item.extension_id === extensionId && item.active
  );
}

function renderExtensionsCatalog() {
  const root = $("#extensions-catalog");
  if (!root) return;
  const extensions = extensionsCatalog?.extensions || [];
  if (!extensions.length) {
    root.innerHTML = `<p class="muted">Каталог пуст или ещё не загружен.</p><div class="actions"><button type="button" class="btn secondary small" id="extensions-catalog-load">Загрузить каталог</button></div>`;
    return;
  }
  root.innerHTML = `<div class="table-wrap"><table class="extensions-table"><thead><tr><th>Название</th><th>Автор</th><th>Версия</th><th>Платформы</th><th>Совместимость</th><th>Подпись</th><th>Статус</th><th></th></tr></thead><tbody>${extensions
    .map((extension) => {
      const latest = (extension.versions || []).find(
        (item) => item.version === extension.latest_version
      ) || {};
      const installed = extensionInstalledFor(extension.id);
      const compatible = latest.compatibility?.compatible === true;
      const signed = latest.signature_valid === true;
      const status = installed
        ? `установлено ${escapeHtml(installed.version)}`
        : "не установлено";
      return `<tr>
        <td><strong>${escapeHtml(extension.name)}</strong><div class="muted">${escapeHtml(extension.description || "")}</div></td>
        <td>${escapeHtml(extension.author || "—")}</td>
        <td>${escapeHtml(extension.latest_version || "—")}</td>
        <td>${escapeHtml((latest.platforms || []).join(", ") || "—")}</td>
        <td>${escapeHtml(extensionCompatibilityText(latest))}</td>
        <td>${escapeHtml(extensionSignatureText(latest))}</td>
        <td>${status}</td>
        <td class="actions">
          <button class="btn small" data-extension-action="install" data-extension-id="${escapeHtml(extension.id)}" ${compatible && signed ? "" : "disabled"}>Установить</button>
          <button class="btn small secondary" data-extension-action="details" data-extension-id="${escapeHtml(extension.id)}">Подробнее</button>
        </td>
      </tr>`;
    })
    .join("")}</tbody></table></div>`;
}

function renderExtensionsInstalled() {
  const root = $("#extensions-installed");
  if (!root) return;
  if (!extensionsInstalled.length) {
    root.innerHTML = `<p class="muted">Установленных расширений нет.</p>`;
    return;
  }
  const versions = {};
  extensionsInstalled.forEach((item) => {
    versions[item.extension_id] = (versions[item.extension_id] || 0) + 1;
  });
  root.innerHTML = `<div class="table-wrap"><table class="extensions-table"><thead><tr><th>Расширение</th><th>Версия</th><th>Включено</th><th>Совместимость</th><th>Установлено</th><th>Последний запуск</th><th>Ошибка</th><th></th></tr></thead><tbody>${extensionsInstalled
    .map((item) => `<tr>
      <td>${escapeHtml(item.extension_id)}${item.active ? ' <span class="badge ok">active</span>' : ""}</td>
      <td>${escapeHtml(item.version)}</td>
      <td>${item.enabled ? "да" : "нет"}</td>
      <td>${escapeHtml(extensionCompatibilityText(item))}</td>
      <td>${fmtDate(item.installed_at)}</td>
      <td>${fmtDate(item.last_run_at)} ${escapeHtml(item.last_run_status || "")}</td>
      <td class="cell-ellipsis" title="${escapeHtml(item.last_error || item.last_run_error || "")}">${fmt(item.last_error || item.last_run_error)}</td>
      <td class="actions">
        ${item.active ? `<button class="btn small secondary" data-extension-action="${item.enabled ? "disable" : "enable"}" data-extension-id="${escapeHtml(item.extension_id)}">${item.enabled ? "Отключить" : "Включить"}</button>` : ""}
        ${item.active && item.update_available ? `<button class="btn small" data-extension-action="update" data-extension-id="${escapeHtml(item.extension_id)}">Обновить</button>` : ""}
        ${item.active && (versions[item.extension_id] || 0) > 1 ? `<button class="btn small secondary" data-extension-action="rollback" data-extension-id="${escapeHtml(item.extension_id)}">Откатить</button>` : ""}
        <button class="btn small secondary" data-extension-action="diagnostics" data-extension-id="${escapeHtml(item.extension_id)}">Диагностика</button>
        <button class="btn small secondary" data-extension-action="compatibility" data-extension-id="${escapeHtml(item.extension_id)}">Совместимость</button>
        <button class="btn small danger" data-extension-action="delete" data-extension-id="${escapeHtml(item.extension_id)}" ${item.active && item.enabled ? "disabled" : ""}>Удалить</button>
      </td>
    </tr>`)
    .join("")}</tbody></table></div>`;
}

function renderExtensionsUpdates() {
  const root = $("#extensions-updates");
  if (!root) return;
  const updates = extensionsInstalled.filter(
    (item) => item.active && item.update_available
  );
  root.innerHTML = updates.length
    ? `<div class="table-wrap"><table class="extensions-table"><thead><tr><th>Расширение</th><th>Установлено</th><th>Доступно</th><th></th></tr></thead><tbody>${updates
        .map((item) => `<tr><td>${escapeHtml(item.extension_id)}</td><td>${escapeHtml(item.version)}</td><td>${escapeHtml(extensionsCatalog?.extensions?.find((ext) => ext.id === item.extension_id)?.latest_version || "—")}</td><td><button class="btn small" data-extension-action="update" data-extension-id="${escapeHtml(item.extension_id)}">Обновить</button></td></tr>`)
        .join("")}</tbody></table></div>`
    : `<p class="muted">Обновлений нет.</p>`;
}

function renderExtensionsOperations() {
  const root = $("#extensions-operations");
  if (!root) return;
  root.innerHTML = extensionsOperations.length
    ? `<div class="table-wrap"><table class="extensions-table"><thead><tr><th>ID</th><th>Расширение</th><th>Операция</th><th>Версии</th><th>Источник</th><th>Статус</th><th>Длительность</th><th>Создано</th><th>Ошибка</th></tr></thead><tbody>${extensionsOperations
        .map((item) => {
          const versions =
            item.source_version || item.target_version
              ? `${escapeHtml(item.source_version || "—")} → ${escapeHtml(item.target_version || "—")}`
              : "—";
          const duration =
            item.duration_ms != null ? `${item.duration_ms} мс` : "—";
          return `<tr><td>${item.id}</td><td>${escapeHtml(item.extension_id || "—")}</td><td>${escapeHtml(item.operation)}</td><td>${versions}</td><td>${escapeHtml(item.source || "—")}</td><td>${escapeHtml(item.status)}</td><td>${duration}</td><td>${fmtDate(item.created_at)}</td><td class="cell-ellipsis" title="${escapeHtml(item.error || "")}">${fmt(item.error)}</td></tr>`;
        })
        .join("")}</tbody></table></div>`
    : `<p class="muted">Операций пока нет.</p>`;
}

function renderExtensionsSettings() {
  if (!extensionsSettings) return;
  $("#extensions-catalog-url").value = extensionsSettings.catalog_url || "";
  $("#extensions-repository").value = extensionsSettings.repository || "";
  $("#extensions-interval").value = extensionsSettings.check_interval_minutes ?? 360;
  $("#extensions-last-sync").textContent = extensionsSettings.last_sync_at
    ? `Последняя синхронизация: ${fmtDate(extensionsSettings.last_sync_at)}${extensionsSettings.last_sync_error ? ` · ${extensionsSettings.last_sync_error}` : ""}`
    : "Каталог ещё не синхронизировался.";
}

function renderBrowserExtensions() {
  renderExtensionsCatalog();
  renderExtensionsInstalled();
  renderExtensionsUpdates();
  renderExtensionsOperations();
  renderExtensionsSettings();
  const status = $("#extensions-status");
  if (status) {
    status.textContent = extensionsCatalog?.stale
      ? `Каталог из кэша${extensionsCatalog.sync_error ? `: ${extensionsCatalog.sync_error}` : ""}`
      : extensionsCatalog
        ? `Каталог: ${extensionsCatalog.extensions?.length || 0} расширений`
        : "Каталог не загружен.";
  }
}

function showExtensionsTab(tab) {
  extensionsTab = tab;
  $$("#extensions-tabs .segmented-btn").forEach((button) => {
    button.classList.toggle("active", button.dataset.extensionsTab === tab);
  });
  ["catalog", "installed", "updates", "operations", "settings"].forEach(
    (name) => {
      $(`#extensions-${name}`)?.classList.toggle("hidden", name !== tab);
    }
  );
  if (tab === "catalog" && !extensionsCatalog) {
    loadExtensionsCatalog().catch(() => {});
  }
}

function handleExtensionAction(event) {
  const button = event.target.closest("[data-extension-action]");
  if (!button) return;
  const extensionId = button.dataset.extensionId;
  const action = button.dataset.extensionAction;
  if (action === "install") installBrowserExtension(extensionId);
  else if (action === "enable") setBrowserExtensionEnabled(extensionId, true);
  else if (action === "disable") setBrowserExtensionEnabled(extensionId, false);
  else if (action === "update") updateBrowserExtension(extensionId);
  else if (action === "rollback") rollbackBrowserExtension(extensionId);
  else if (action === "delete") deleteBrowserExtension(extensionId);
  else if (action === "diagnostics") showBrowserExtensionDiagnostics(extensionId);
  else if (action === "compatibility") checkBrowserExtensionCompatibility(extensionId);
  else if (action === "details") {
    const extension = (extensionsCatalog?.extensions || []).find(
      (item) => item.id === extensionId
    );
    alert(JSON.stringify(extension || {}, null, 2));
  }
}

async function loadExtensionsCatalog() {
  try {
    extensionsCatalog = await extensionApi("/api/browser/extensions/catalog");
    renderBrowserExtensions();
  } catch (error) {
    const status = $("#extensions-status");
    if (status) status.textContent = `Каталог недоступен: ${error.message}`;
  }
}

async function loadBrowserExtensions() {
  try {
    const [state, operations] = await Promise.all([
      extensionApi("/api/browser/extensions"),
      extensionApi("/api/browser/extensions/operations").catch(() => ({ items: [] })),
    ]);
    extensionsInstalled = state.installed || [];
    extensionsSettings = state.settings || null;
    extensionsOperations = operations.items || [];
    renderBrowserExtensions();
  } catch (error) {
    const status = $("#extensions-status");
    if (status) status.textContent = `Не удалось загрузить расширения: ${error.message}`;
  }
}

async function refreshExtensionsCatalog() {
  const status = $("#extensions-status");
  if (status) status.textContent = "Обновление каталога…";
  try {
    extensionsCatalog = await extensionApi("/api/browser/extensions/catalog/refresh", { method: "POST" });
    await loadBrowserExtensions();
    toast("Каталог обновлён");
  } catch (error) {
    if (status) status.textContent = `Ошибка каталога: ${error.message}`;
    toast(error.message, true);
  }
}

async function installBrowserExtension(extensionId) {
  try {
    const result = await extensionApi(`/api/browser/extensions/${encodeURIComponent(extensionId)}/install`, { method: "POST", body: JSON.stringify({}) });
    toast(`Установлено ${result.version || ""}`);
    await loadBrowserExtensions();
  } catch (error) {
    toast(error.message, true);
  }
}

async function setBrowserExtensionEnabled(extensionId, enabled) {
  try {
    await extensionApi(`/api/browser/extensions/${encodeURIComponent(extensionId)}/enabled`, { method: "PUT", body: JSON.stringify({ enabled }) });
    await loadBrowserExtensions();
    toast(enabled ? "Расширение включено" : "Расширение отключено");
  } catch (error) {
    toast(error.message, true);
  }
}

async function updateBrowserExtension(extensionId) {
  try {
    const result = await extensionApi(`/api/browser/extensions/${encodeURIComponent(extensionId)}/update`, { method: "POST" });
    toast(result.status === "up_to_date" ? "Обновлений нет" : "Расширение обновлено");
    await loadBrowserExtensions();
  } catch (error) {
    toast(error.message, true);
  }
}

async function rollbackBrowserExtension(extensionId) {
  try {
    const result = await extensionApi(`/api/browser/extensions/${encodeURIComponent(extensionId)}/rollback`, { method: "POST", body: JSON.stringify({}) });
    toast(`Откат к ${result.version}`);
    await loadBrowserExtensions();
  } catch (error) {
    toast(error.message, true);
  }
}

async function deleteBrowserExtension(extensionId) {
  if (!confirm(`Удалить расширение ${extensionId}?`)) return;
  try {
    await extensionApi(`/api/browser/extensions/${encodeURIComponent(extensionId)}`, { method: "DELETE" });
    await loadBrowserExtensions();
    toast("Расширение удалено");
  } catch (error) {
    toast(error.message, true);
  }
}

async function showBrowserExtensionDiagnostics(extensionId) {
  try {
    const data = await extensionApi(`/api/browser/extensions/${encodeURIComponent(extensionId)}/diagnostics`);
    alert(JSON.stringify(data, null, 2));
  } catch (error) {
    toast(error.message, true);
  }
}

async function checkBrowserExtensionCompatibility(extensionId) {
  const status = $("#extensions-status");
  if (status) status.textContent = "Проверка совместимости…";
  try {
    const result = await extensionApi(
      `/api/browser/extensions/${encodeURIComponent(extensionId)}/compatibility-check`,
      { method: "POST" }
    );
    const lines = [
      result.compatible ? "Совместимо" : "Несовместимо",
      `Chromium: ${result.chromium || "—"}`,
      `Playwright: ${result.playwright || "—"}`,
      `Инициализация: ${result.initialized ? "да" : "нет"}`,
      `Длительность: ${result.duration_ms} мс`,
    ];
    if (result.reasons && result.reasons.length) {
      lines.push("Причины: " + result.reasons.join("; "));
    }
    alert(lines.join("\n"));
    if (status) {
      status.textContent = result.compatible
        ? "Проверка совместимости пройдена."
        : "Проверка совместимости не пройдена.";
    }
  } catch (error) {
    if (status) status.textContent = `Ошибка проверки: ${error.message}`;
    toast(error.message, true);
  }
}

async function saveExtensionsSettings(event) {
  event.preventDefault();
  try {
    extensionsSettings = await extensionApi("/api/browser/extensions/settings", {
      method: "PUT",
      body: JSON.stringify({
        catalog_url: $("#extensions-catalog-url").value.trim(),
        repository: $("#extensions-repository").value.trim(),
        check_interval_minutes: Number($("#extensions-interval").value),
      }),
    });
    renderExtensionsSettings();
    toast("Настройки расширений сохранены");
  } catch (error) {
    toast(error.message, true);
  }
}

async function saveBrowserSettings(event) {
  event.preventDefault();
  const button = event.target.querySelector("button[type=submit]");
  const status = $("#browser-status");
  if (button) button.disabled = true;
  try {
    const preset = $("#browser-ua-preset").value;
    const userAgent = preset === "custom" ? $("#browser-ua-value").value.trim() : "";
    const data = await api("/api/settings/browser", {
      method: "PUT",
      body: JSON.stringify({
        ua_override: $("#browser-ua-override").checked,
        user_agent: userAgent,
        visible: $("#browser-visible").checked,
        captcha_pause_minutes: Number($("#browser-captcha-pause").value || 0),
        super_debug_enabled: $("#browser-super-debug").checked,
      }),
    });
    if (status) status.textContent = "Настройки сохранены.";
    toast("Экспериментальные настройки сохранены");
    await loadBrowserDiagnostics();
    return data;
  } catch (error) {
    if (status) status.textContent = `Ошибка: ${error.message}`;
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

async function loadBrowserDiagnostics() {
  const el = $("#browser-diagnostics");
  if (!el) return;
  try {
    const data = await api("/api/browser/diagnostics");
    if (!data.available) {
      el.textContent = "Диагностика: данных последнего сбора пока нет.";
      return;
    }
    const mode = data.browser_mode === "visible" ? "видимый" : "headless";
    const parts = [
      `Режим последнего сбора: ${mode}`,
      `User-Agent: ${data.user_agent || "—"}`,
    ];
    if (data.blocked) {
      parts.push(
        `Блокировка: ${data.block_kind || "unknown"} (${data.block_reason || "—"})`
      );
    }
    el.textContent = parts.join(" · ");
  } catch (error) {
    el.textContent = `Диагностика недоступна: ${error.message}`;
  }
}

async function loadScheduleJitter() {
  const status = $("#schedule-jitter-status");
  try {
    const data = await api("/api/settings/schedule");
    $("#schedule-jitter").value = data.jitter_seconds ?? 0;
    if (status) status.textContent = "Настройки загружены.";
  } catch (error) {
    if (status) {
      status.textContent = `Не удалось загрузить настройки: ${error.message}`;
    }
  }
}

async function saveScheduleJitter(event) {
  event.preventDefault();
  const button = event.target.querySelector("button[type=submit]");
  const status = $("#schedule-jitter-status");
  if (button) button.disabled = true;
  try {
    const data = await api("/api/settings/schedule", {
      method: "PUT",
      body: JSON.stringify({
        jitter_seconds: Number($("#schedule-jitter").value || 0),
      }),
    });
    $("#schedule-jitter").value = data.jitter_seconds ?? 0;
    if (status) status.textContent = "Настройки сохранены.";
    toast("Отклонение интервала сохранено");
  } catch (error) {
    if (status) status.textContent = `Ошибка: ${error.message}`;
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

let proxyEntries = [];
let proxySettings = null;
let proxyParseTimer = null;

function renderProxyEntries(entries, selectedRaw) {
  proxyEntries = entries || [];
  const select = $("#proxy-selected");
  if (!select) return;
  const current = selectedRaw ?? select.value;
  select.innerHTML = proxyEntries
    .map((entry) => {
      const label = entry.valid
        ? entry.display
        : `${entry.raw} — ${entry.error || "ошибка"}`;
      return `<option value="${escapeHtml(entry.raw)}" ${entry.valid ? "" : "disabled"}>${escapeHtml(label)}</option>`;
    })
    .join("");
  if (
    current &&
    proxyEntries.some((entry) => entry.raw === current && entry.valid)
  ) {
    select.value = current;
  } else {
    const firstValid = proxyEntries.find((entry) => entry.valid);
    if (firstValid) select.value = firstValid.raw;
  }
  updateProxyModeFields();
}

function updateProxyModeFields() {
  const mode = $("#proxy-mode")?.value || "direct";
  const row = $("#proxy-selected-row");
  if (row) row.classList.toggle("hidden", mode !== "manual");
  const position = $("#proxy-position");
  if (!position) return;
  if (mode === "auto" || mode === "auto_wrap") {
    const total = proxyEntries.filter((entry) => entry.valid).length;
    const current = proxySettings
      ? Number(proxySettings.position || 0) + 1
      : 1;
    position.textContent = `Текущая позиция: ${Math.min(current, total || 1)} из ${total || 0}`;
  } else {
    position.textContent = "";
  }
}

async function loadProxySettings() {
  const status = $("#proxy-status");
  try {
    const data = await api("/api/settings/proxy");
    proxySettings = data;
    $("#proxy-list").value = data.list_text || "";
    $("#proxy-mode").value = data.mode || "direct";
    renderProxyEntries(data.entries || [], data.selected || "");
    const last = $("#proxy-last");
    if (last) {
      last.textContent = data.last_used
        ? `Последний использованный прокси: ${data.last_used}`
        : "";
    }
    if (status) status.textContent = "Настройки загружены.";
    renderProxyEvents(data.events || []);
  } catch (error) {
    if (status) {
      status.textContent = `Не удалось загрузить настройки: ${error.message}`;
    }
  }
}

async function parseProxyText() {
  const text = $("#proxy-list")?.value || "";
  const data = await api("/api/settings/proxy/parse", {
    method: "POST",
    body: JSON.stringify({ list_text: text }),
  });
  renderProxyEntries(data.entries || [], $("#proxy-selected")?.value || "");
  return data.entries || [];
}

async function saveProxySettings(event) {
  event.preventDefault();
  const button = event.target.querySelector("button[type=submit]");
  const status = $("#proxy-status");
  if (button) button.disabled = true;
  try {
    const data = await api("/api/settings/proxy", {
      method: "PUT",
      body: JSON.stringify({
        list_text: $("#proxy-list").value,
        mode: $("#proxy-mode").value,
        selected: $("#proxy-selected").value,
      }),
    });
    proxySettings = { ...proxySettings, ...data };
    if (status) status.textContent = "Настройки сохранены.";
    toast("Настройки прокси сохранены");
    await loadProxySettings();
  } catch (error) {
    if (status) status.textContent = `Ошибка: ${error.message}`;
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

function renderProxyCheckResults(results) {
  const root = $("#proxy-check-results");
  if (!root) return;
  if (!results.length) {
    root.innerHTML = `<p class="muted">В списке нет прокси.</p>`;
    return;
  }
  root.innerHTML = `<div class="table-wrap"><table><thead><tr><th>Прокси</th><th>Результат</th><th>Ошибка</th><th>мс</th></tr></thead><tbody>${results
    .map(
      (item) =>
        `<tr><td>${escapeHtml(item.display || "—")}</td><td>${escapeHtml(item.status || "—")}</td><td>${escapeHtml(item.error || "—")}</td><td>${escapeHtml(item.elapsed_ms ?? "—")}</td></tr>`
    )
    .join("")}</tbody></table></div>`;
}

async function checkProxyList() {
  const button = $("#proxy-check-list");
  const status = $("#proxy-status");
  if (button) button.disabled = true;
  if (status) status.textContent = "Проверяю список…";
  try {
    const data = await api("/api/settings/proxy/check", {
      method: "POST",
      body: JSON.stringify({ list_text: $("#proxy-list").value }),
    });
    renderProxyCheckResults(data.results || []);
    if (status) status.textContent = "Проверка завершена.";
  } catch (error) {
    if (status) status.textContent = `Ошибка проверки: ${error.message}`;
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

async function checkSelectedProxy() {
  const button = $("#proxy-check-one");
  const status = $("#proxy-status");
  const selected = $("#proxy-selected").value;
  if (!selected) {
    toast("Сначала выберите прокси", true);
    return;
  }
  if (button) button.disabled = true;
  if (status) status.textContent = "Проверяю выбранный прокси…";
  try {
    const entries = await parseProxyText();
    const index = entries.findIndex((entry) => entry.raw === selected);
    if (index < 0) {
      throw new Error("Выбранный прокси отсутствует в списке");
    }
    const data = await api("/api/settings/proxy/check-one", {
      method: "POST",
      body: JSON.stringify({
        list_text: $("#proxy-list").value,
        index,
      }),
    });
    renderProxyCheckResults([data]);
    if (status) status.textContent = "Проверка завершена.";
  } catch (error) {
    if (status) status.textContent = `Ошибка проверки: ${error.message}`;
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

function renderProxyEvents(events) {
  const root = $("#proxy-events");
  if (!root) return;
  if (!events.length) {
    root.innerHTML = `<p class="muted">Событий пока нет.</p>`;
    return;
  }
  root.innerHTML = `<table><thead><tr><th>Время</th><th>Поиск</th><th>Прокси</th><th>Результат</th><th>Ошибка</th><th>Переключение</th></tr></thead><tbody>${events
    .map(
      (item) =>
        `<tr><td>${fmtDate(item.created_at)}</td><td>${fmt(item.search_name || item.search_id || "—")}</td><td>${fmt(item.proxy)}</td><td>${fmt(item.result)}</td><td>${fmt(item.error)}</td><td>${item.switched ? `да → ${fmt(item.next_proxy)}` : "нет"}</td></tr>`
    )
    .join("")}</tbody></table>`;
}

function renderManualState(manual) {
  const banner = $("#manual-banner");
  if (!banner) return;
  const waiting = Boolean(manual && manual.state === "waiting");
  banner.classList.toggle("hidden", !waiting);
  if (!waiting) return;
  const reason = $("#manual-reason");
  if (reason) {
    const labels = {
      captcha: "CAPTCHA или интерактивная проверка",
      ip_block: "Ограничение доступа (возможно, по IP)",
      interactive_check: "Интерактивная проверка",
    };
    reason.textContent = `Причина: ${labels[manual.reason] || manual.reason || "неизвестна"}.`;
  }
}

async function loadManualState() {
  try {
    const data = await api("/api/browser/manual");
    renderManualState(data);
  } catch (error) {
    // The scheduler page already reports connection errors elsewhere.
  }
}

async function sendManualAction(action) {
  try {
    await api("/api/browser/manual", {
      method: "POST",
      body: JSON.stringify({ action }),
    });
    toast(action === "continue" ? "Сбор продолжается" : "Сбор отменяется");
    // Hide the banner optimistically; the 5s poll re-shows it if the
    // collector has not picked the action up yet.
    renderManualState({ state: "" });
  } catch (error) {
    toast(error.message, true);
  }
}

function bindCommon() {
  $$("#chart-range .segmented-btn").forEach((button) => {
    button.addEventListener("click", () => {
      dashboardChartDays = Number(button.dataset.days) === 30 ? 30 : 7;
      $$("#chart-range .segmented-btn").forEach((item) => {
        item.classList.toggle("active", item === button);
      });
      if (dashboardChartData) {
        renderDashboardChart({ chart: dashboardChartData });
      }
    });
  });
  $("#refresh-dashboard")?.addEventListener("click", () => loadDashboard().catch((e) => toast(e.message, true)));
  $("#refresh-listings")?.addEventListener("click", () => loadListings(listingPage).catch((e) => toast(e.message, true)));
  $("#refresh-scans")?.addEventListener("click", () => loadScans(scanPage).catch((e) => toast(e.message, true)));
  $("#scheduler-refresh")?.addEventListener("click", () => loadScheduler().catch((e) => toast(e.message, true)));
  $("#scheduler-log-tail")?.addEventListener("click", scrollSchedulerLogToTail);
  $("#scheduler-log")?.addEventListener("scroll", syncSchedulerLogTailButton, { passive: true });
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
  $("#search-telegram-profiles")?.addEventListener("change", (event) => {
    if (!event.target.classList.contains("search-telegram-profile")) return;
    const wrapper = event.target.closest(".telegram-binding");
    const details = wrapper?.querySelector(".telegram-binding-details");
    if (details) details.classList.toggle("hidden", !event.target.checked);
  });
  $("#search-ai-filter-enabled")?.addEventListener(
    "change",
    updateBindingAiPassedState
  );
  $("#search-ai-min-score")?.addEventListener(
    "input",
    updateBindingAiPassedState
  );
  $$(".search-ai-verdict").forEach((checkbox) =>
    checkbox.addEventListener("change", updateBindingAiPassedState)
  );
  $("#searches-table")?.addEventListener("click", handleSearchAction);
  $("#listing-filters")?.addEventListener("submit", (event) => { event.preventDefault(); loadListings(1).catch((e) => toast(e.message, true)); });
  $("#listing-filters")?.addEventListener("input", updateFilterCount);
  $("#listing-filters")?.addEventListener("change", updateFilterCount);
  $("#reset-listing-filters")?.addEventListener("click", resetListingFilters);
  $("#toggle-advanced-filters")?.addEventListener("click", toggleAdvancedFilters);
  $("#scan-filters")?.addEventListener("submit", (event) => { event.preventDefault(); loadScans(1).catch((e) => toast(e.message, true)); });
  $("#reset-scan-filters")?.addEventListener("click", resetScanFilters);
  $("#telegram-form")?.addEventListener("submit", saveTelegram);
  $("#telegram-clear")?.addEventListener("click", clearTelegram);
  $("#telegram-check")?.addEventListener("click", checkTelegram);
  $("#telegram-test")?.addEventListener("click", testTelegram);
  $("#telegram-proxy-mode")?.addEventListener("change", updateTelegramProxyFields);
  $("#telegram-proxy-selection")?.addEventListener("change", updateTelegramProxyFields);
  $("#telegram-proxy-require-check")?.addEventListener("change", updateTelegramProxyFields);
  $("#telegram-profile-add")?.addEventListener("click", () => openTelegramProfileForm());
  $("#telegram-profile-cancel")?.addEventListener("click", closeTelegramProfileForm);
  $("#telegram-profile-form")?.addEventListener("submit", saveTelegramProfile);
  $("#telegram-profiles-list")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-profile-action]");
    if (!button) return;
    const id = Number(button.dataset.profileId);
    const action = button.dataset.profileAction;
    if (action === "edit") {
      const profile = telegramProfilesAll.find((item) => Number(item.id) === id);
      openTelegramProfileForm(profile || null);
    } else if (action === "delete") {
      deleteTelegramProfile(id);
    } else if (action === "check") {
      checkTelegramProfile(id);
    } else if (action === "test") {
      testTelegramProfile(id);
    } else if (action === "details") {
      const select = $("#telegram-history-profile");
      if (select) select.value = String(id);
      loadTelegramHistory().catch((error) => toast(error.message, true));
      document
        .querySelector(".telegram-history-panel")
        ?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  });
  $("#telegram-profiles-period")?.addEventListener("change", () =>
    loadTelegramProfiles().catch((error) => toast(error.message, true))
  );
  $("#telegram-history-apply")?.addEventListener("click", () =>
    loadTelegramHistory().catch((error) => toast(error.message, true))
  );
  $("#telegram-history-reset")?.addEventListener("click", () => {
    ["#telegram-history-profile", "#telegram-history-search",
     "#telegram-history-status", "#telegram-history-event",
     "#telegram-history-since", "#telegram-history-until"].forEach(
      (selector) => {
        const field = $(selector);
        if (field) field.value = "";
      }
    );
    loadTelegramHistory().catch((error) => toast(error.message, true));
  });
  $("#timezone-form")?.addEventListener("submit", saveTimezone);
  $("#ai-form")?.addEventListener("submit", saveAI);
  $("#ai-auto-form")?.addEventListener("submit", saveAIAuto);
  $("#ai-check")?.addEventListener("click", checkAI);
  $("#ai-models")?.addEventListener("click", loadAIModels);
  $("#ai-clear-key")?.addEventListener("click", clearAIKey);
  $("#toggle-ai-key")?.addEventListener("click", toggleAIKey);
  $("#add-ai-profile")?.addEventListener("click", () => openAIProfileModal());
  $("#refresh-ai-profiles")?.addEventListener("click", () => loadAIProfiles().catch((e) => toast(e.message, true)));
  $("#ai-profile-cancel")?.addEventListener("click", closeAIProfileModal);
  $("#ai-profile-form")?.addEventListener("submit", submitAIProfileForm);
  $("#ai-profiles-table")?.addEventListener("click", handleAIProfileAction);
  $("#ai-test-close")?.addEventListener("click", closeAITestModal);
  $("#ai-test-run")?.addEventListener("click", runAITest);
  $("#db-cleanup")?.addEventListener("click", openCleanupModal);
  $("#cleanup-cancel")?.addEventListener("click", closeCleanupModal);
  $("#cleanup-confirm")?.addEventListener("click", runCleanup);
  $("#db-maintenance-refresh")?.addEventListener("click", () => loadMaintenance().catch((e) => toast(e.message, true)));
  $("#storage-form")?.addEventListener("submit", saveStorageSettings);
  $("#storage-refresh")?.addEventListener("click", () => loadMaintenance().catch((e) => toast(e.message, true)));
  $("#storage-prune")?.addEventListener("click", openStoragePruneModal);
  $("#storage-prune-cancel")?.addEventListener("click", closeStoragePruneModal);
  $("#storage-prune-confirm")?.addEventListener("click", runStorageMaintenance);
  $("#backup-export-button")?.addEventListener("click", () => exportBackup());
  $("#backup-inspect-button")?.addEventListener("click", () => inspectBackup());
  $("#backup-import-button")?.addEventListener("click", () => importBackup());
  $("#browser-form")?.addEventListener("submit", saveBrowserSettings);
  $("#extensions-settings-form")?.addEventListener("submit", saveExtensionsSettings);
  $("#extensions-refresh")?.addEventListener("click", refreshExtensionsCatalog);
  $("#extensions-tabs")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-extensions-tab]");
    if (!button) return;
    showExtensionsTab(button.dataset.extensionsTab);
  });
  ["#extensions-catalog", "#extensions-installed", "#extensions-updates"].forEach(
    (selector) => {
      $(selector)?.addEventListener("click", handleExtensionAction);
    }
  );
  $("#extensions-catalog")?.addEventListener("click", (event) => {
    if (event.target.id === "extensions-catalog-load") {
      loadExtensionsCatalog().catch(() => {});
    }
  });
  $("#schedule-jitter-form")?.addEventListener("submit", saveScheduleJitter);
  $("#proxy-form")?.addEventListener("submit", saveProxySettings);
  $("#proxy-mode")?.addEventListener("change", updateProxyModeFields);
  $("#proxy-check-list")?.addEventListener("click", checkProxyList);
  $("#proxy-check-one")?.addEventListener("click", checkSelectedProxy);
  $("#proxy-list")?.addEventListener("input", () => {
    clearTimeout(proxyParseTimer);
    proxyParseTimer = setTimeout(() => {
      parseProxyText().catch(() => {});
    }, 400);
  });
  $("#browser-ua-override")?.addEventListener("change", updateBrowserUaFields);
  $("#browser-ua-preset")?.addEventListener("change", updateBrowserUaFields);
  $("#manual-continue")?.addEventListener("click", () => sendManualAction("continue"));
  $("#manual-cancel")?.addEventListener("click", () => sendManualAction("cancel"));
  $$("[data-close-modal]").forEach((button) => {
    button.addEventListener("click", () => {
      const modal = button.closest(".modal");
      if (modal) modal.classList.add("hidden");
    });
  });
  $("#toggle-token")?.addEventListener("click", () => {
    const input = $("#telegram-token");
    if (!input.value) {
      // The saved token is never returned by the API; only a newly typed
      // value can be revealed.
      toast(
        "Сохранённый токен не отображается. Введите новый токен, чтобы показать его."
      );
      return;
    }
    input.type = input.type === "password" ? "text" : "password";
    $("#toggle-token").textContent = input.type === "password" ? "Показать" : "Скрыть";
  });
  $("#telegram-token")?.addEventListener("input", () => {
    const input = $("#telegram-token");
    if (!input.value) {
      input.type = "password";
      $("#toggle-token").textContent = "Показать";
    }
  });
}

async function init() {
  initTheme();
  initSidebar();
  bindCommon();
  loadSidebarStatus().catch(() => {});
  if (page !== "dashboard") {
    // On the dashboard the 20s refresh already updates the sidebar status
    // from /api/stats, so a second timer would be redundant.
    setInterval(() => {
      if (!document.hidden) loadSidebarStatus().catch(() => {});
    }, 30000);
  }
  try {
    if (page === "dashboard") await loadDashboard();
    if (page === "searches") { await loadAIProfiles(); await loadSearches(); }
    if (page === "listings") { await loadSearches(); await loadListings(1); }
    if (page === "scheduler") { await loadScheduler(); await loadManualState(); }
    if (page === "history") { await loadSearches(); await loadScans(1); }
    if (page === "settings") { initSettingsNav(); await loadTelegram(); await loadTimezone(); await loadAI(); await loadAIAuto(); await loadStorageSettings(); await loadBrowserSettings(); await loadBrowserExtensions(); await loadScheduleJitter(); await loadProxySettings(); await loadMaintenance(); await loadBackupEvents(); }
    if (page === "ai_profiles") { await loadAIProfiles(); await loadAIProviderState(); await loadAIStats(); }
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
  if (page === "scheduler") {
    setInterval(() => {
      if (!document.hidden) loadManualState();
    }, 5000);
  }
}

document.addEventListener("DOMContentLoaded", init);
