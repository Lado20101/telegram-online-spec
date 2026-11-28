const state = {
  users: [],
  selectedUserId: null,
  periodDays: 1,
  chartDate: "",
  logsMode: "sessions", // "sessions" | "logs"
  authStatus: null,
  ws: null,
};

const tzOffsetMinutes = -new Date().getTimezoneOffset();

const STATUS_LABELS = {
  online: "В сети",
  offline: "Офлайн",
  recently: "Был(а) недавно",
  last_week: "На этой неделе",
  last_month: "В этом месяце",
  hidden: "Скрыт",
  paused: "На паузе",
  unknown: "Не проверен",
};

const SOURCE_LABELS = {
  event: "Real-time",
  poll: "Опрос",
  shutdown: "Остановка",
  recovery: "Восстановление",
  paused: "Пауза",
  logout: "Выход",
};

function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatDuration(seconds) {
  const s = Math.max(0, Math.floor(seconds || 0));
  if (s < 60) return `${s} сек`;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (h > 0) return `${h} ч ${m} мин`;
  return `${m} мин ${rem} сек`;
}

function formatDateTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function formatTimeOnly(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString("ru-RU", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!res.ok) {
    let msg = `Ошибка ${res.status}`;
    try {
      const data = await res.json();
      if (data.detail) msg = data.detail;
    } catch (_) {}
    throw new Error(msg);
  }
  return res.json();
}

// ---- Auth Status & Modal ----

async function loadAuthStatus() {
  try {
    state.authStatus = await api("/api/telegram/status");
    renderAuthStatus();
  } catch (err) {
    console.error(err);
  }
}

function renderAuthStatus() {
  const s = state.authStatus;
  if (!s) return;
  const pill = document.getElementById("tgStatusPill");
  const text = document.getElementById("tgStatusText");
  const btnPoll = document.getElementById("btnPollNow");

  pill.classList.remove("status-ok", "status-warn", "status-err");

  if (s.state === "connected") {
    pill.classList.add("status-ok");
    const who = s.account_username ? `@${s.account_username}` : (s.account_name || s.phone || "Telegram");
    text.textContent = `Подключен: ${who}`;
    btnPoll.disabled = false;
  } else if (s.state === "awaiting_code") {
    pill.classList.add("status-warn");
    text.textContent = "Ожидается код подтверждения";
    btnPoll.disabled = true;
  } else if (s.state === "awaiting_password") {
    pill.classList.add("status-warn");
    text.textContent = "Ожидается пароль 2FA";
    btnPoll.disabled = true;
  } else if (s.state === "connecting") {
    pill.classList.add("status-warn");
    text.textContent = "Подключение...";
    btnPoll.disabled = true;
  } else if (s.state === "error") {
    pill.classList.add("status-err");
    text.textContent = "Ошибка Telegram";
    btnPoll.disabled = true;
  } else {
    pill.classList.add("status-warn");
    text.textContent = "Telegram не подключен";
    btnPoll.disabled = true;
  }

  // Modal fields sync
  if (s.api_id) document.getElementById("cfgApiId").value = s.api_id;
  if (s.phone) document.getElementById("cfgPhone").value = s.phone;
  if (s.poll_interval_sec) document.getElementById("cfgPollInterval").value = s.poll_interval_sec;

  const banner = document.getElementById("authCurrentAccount");
  const btnLogout = document.getElementById("btnLogoutTg");
  if (s.state === "connected") {
    banner.textContent = `Активный аккаунт: ${s.account_name || ""} ${s.account_username ? "(@" + s.account_username + ")" : ""}`;
    banner.classList.remove("hidden");
    btnLogout.classList.remove("hidden");
  } else {
    banner.classList.add("hidden");
    btnLogout.classList.add("hidden");
  }

  const codeForm = document.getElementById("tgCodeForm");
  const passForm = document.getElementById("tgPasswordForm");
  codeForm.classList.toggle("hidden", s.state !== "awaiting_code");
  passForm.classList.toggle("hidden", s.state !== "awaiting_password");

  const errEl = document.getElementById("authModalError");
  if (s.last_error) {
    errEl.textContent = s.last_error;
    errEl.classList.remove("hidden");
  } else {
    errEl.classList.add("hidden");
  }
}

function openAuthModal() {
  document.getElementById("authModal").classList.remove("hidden");
  renderAuthStatus();
}

function closeAuthModal() {
  document.getElementById("authModal").classList.add("hidden");
}

// ---- Users ----

async function loadUsers() {
  state.users = await api(`/api/users?tz_offset=${tzOffsetMinutes}`);
  if (state.users.length > 0 && !state.users.some((u) => u.id === state.selectedUserId)) {
    state.selectedUserId = state.users[0].id;
  }
  if (state.users.length === 0) {
    state.selectedUserId = null;
  }
  renderUsers();
  syncLogUserSelect();
}

function renderUsers() {
  const listEl = document.getElementById("usersList");
  document.getElementById("usersCountBadge").textContent = String(state.users.length);

  if (state.users.length === 0) {
    listEl.innerHTML = `<div class="empty-state">Список пуст. Добавьте @username или номер телефона выше.</div>`;
    return;
  }

  listEl.innerHTML = state.users
    .map((u) => {
      const selectedClass = u.id === state.selectedUserId ? "selected" : "";
      const title = escapeHtml(u.display_name || u.identifier);
      const sub = u.username ? `@${escapeHtml(u.username)}` : escapeHtml(u.identifier);
      const statusText = STATUS_LABELS[u.current_status] || u.current_status;
      const lastSeen = u.current_status === "online" ? "Сейчас в сети" : u.last_seen_at ? `Был(а): ${formatDateTime(u.last_seen_at)}` : statusText;
      const toggleLabel = u.is_active ? "Пауза" : "Старт";
      const errHtml = u.error_message ? `<div class="user-error">${escapeHtml(u.error_message)}</div>` : "";

      return `
        <div class="user-item ${selectedClass}" data-user-id="${u.id}">
          <div class="user-item-top">
            <div class="user-name-wrap">
              <span class="presence-dot ${escapeHtml(u.current_status)}"></span>
              <div style="min-width:0">
                <div class="user-title">${title}</div>
                <div class="user-sub">${sub}</div>
              </div>
            </div>
            <div class="user-actions">
              <button type="button" class="mini-btn" data-action="toggle" data-id="${u.id}" data-active="${u.is_active ? "1" : "0"}">${toggleLabel}</button>
              <button type="button" class="mini-btn del" data-action="delete" data-id="${u.id}">Удалить</button>
            </div>
          </div>
          <div class="user-meta-row">
            <span>${escapeHtml(lastSeen)}</span>
            <span>Сегодня: <strong>${formatDuration(u.today_online_seconds)}</strong></span>
          </div>
          ${errHtml}
        </div>
      `;
    })
    .join("");
}

function syncLogUserSelect() {
  const select = document.getElementById("logUserFilter");
  const prev = select.value;
  select.innerHTML = `<option value="">Все люди</option>` +
    state.users
      .map((u) => `<option value="${u.id}">${escapeHtml(u.display_name || u.identifier)}</option>`)
      .join("");
  if (prev && state.users.some((u) => String(u.id) === prev)) {
    select.value = prev;
  }
}

// ---- Chart ----

async function loadChart() {
  const titleEl = document.getElementById("chartTitle");
  const subEl = document.getElementById("chartSubtitle");

  if (!state.selectedUserId) {
    titleEl.textContent = "График онлайна";
    subEl.textContent = "Добавьте и выберите человека слева для просмотра графика";
    clearChart();
    return;
  }

  const user = state.users.find((u) => u.id === state.selectedUserId);
  titleEl.textContent = `График онлайна — ${user ? (user.display_name || user.identifier) : ""}`;
  subEl.textContent = user
    ? `Текущий статус: ${STATUS_LABELS[user.current_status] || user.current_status}`
    : "";

  const dateParam = state.chartDate ? `&date=${encodeURIComponent(state.chartDate)}` : "";
  const data = await api(
    `/api/users/${state.selectedUserId}/chart?days=${state.periodDays}${dateParam}&tz_offset=${tzOffsetMinutes}`
  );
  renderChart(data);
}

function clearChart() {
  document.getElementById("kpiTotalTime").textContent = "—";
  document.getElementById("kpiSessions").textContent = "—";
  document.getElementById("kpiAvgSession").textContent = "—";
  document.getElementById("kpiMaxSession").textContent = "—";
  document.getElementById("timelineDateLabel").textContent = "—";
  document.getElementById("timelineBar").innerHTML = "";
  document.getElementById("barChartSvg").innerHTML = "";
}

function renderChart(data) {
  const s = data.summary;
  document.getElementById("kpiTotalTime").textContent = formatDuration(s.total_seconds);
  document.getElementById("kpiSessions").textContent = String(s.session_count);
  document.getElementById("kpiAvgSession").textContent = formatDuration(s.avg_session_seconds);
  document.getElementById("kpiMaxSession").textContent = formatDuration(s.longest_session_seconds);

  document.getElementById("timelineDateLabel").textContent = data.date_label;
  document.getElementById("barChartLabel").textContent =
    data.granularity === "hourly"
      ? "Активность по часам (минуты в сети)"
      : `Активность по дням за ${data.days} дн. (минуты в сети)`;

  // Render 24h timeline bar
  const bar = document.getElementById("timelineBar");
  bar.innerHTML = data.timeline_segments
    .map((seg) => {
      const tip = `${formatTimeOnly(seg.started_at)} — ${seg.is_active ? "сейчас" : formatTimeOnly(seg.ended_at)} (${formatDuration(seg.duration_seconds)})`;
      return `<div class="timeline-seg ${seg.is_active ? "live" : ""}" style="left:${seg.start_pct}%;width:${seg.width_pct}%" data-tip="${escapeHtml(tip)}"></div>`;
    })
    .join("");

  renderBarSvg(data.buckets);
}

function renderBarSvg(buckets) {
  const svg = document.getElementById("barChartSvg");
  const W = 800;
  const H = 220;
  const padL = 44;
  const padR = 14;
  const padT = 18;
  const padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const maxMinutes = Math.max(10, ...buckets.map((b) => b.minutes));
  const niceMax = Math.ceil(maxMinutes / 10) * 10;

  let html = "";
  const gridSteps = 4;
  for (let i = 0; i <= gridSteps; i++) {
    const val = Math.round((niceMax / gridSteps) * i);
    const y = padT + plotH - (plotH * i) / gridSteps;
    html += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#232b36" stroke-width="1" />`;
    html += `<text x="${padL - 8}" y="${y + 4}" text-anchor="end" fill="#8b949e" font-size="11">${val}м</text>`;
  }

  const count = buckets.length || 1;
  const step = plotW / count;
  const barW = Math.max(6, Math.min(34, step * 0.68));
  const labelStride = count > 16 ? 2 : 1;

  buckets.forEach((b, idx) => {
    const ratio = niceMax > 0 ? b.minutes / niceMax : 0;
    const h = Math.max(0, ratio * plotH);
    const x = padL + idx * step + (step - barW) / 2;
    const y = padT + plotH - h;
    const tip = `${b.label}: ${formatDuration(b.seconds)}`;

    html += `<rect class="chart-bar-rect" x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(h, b.seconds > 0 ? 2 : 0).toFixed(1)}" rx="4" fill="#388bfd" data-tip="${escapeHtml(tip)}" style="cursor:pointer" />`;

    if (idx % labelStride === 0) {
      const lx = padL + idx * step + step / 2;
      html += `<text x="${lx.toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="#8b949e" font-size="10.5">${escapeHtml(b.label)}</text>`;
    }
  });

  svg.innerHTML = html;
}

// ---- Logs Table ----

async function loadLogs() {
  const userFilter = document.getElementById("logUserFilter").value;
  const statusFilter = document.getElementById("logStatusFilter").value;
  const thead = document.getElementById("logsTableHead");
  const tbody = document.getElementById("logsTableBody");

  const params = new URLSearchParams();
  if (userFilter) params.set("user_id", userFilter);
  params.set("limit", "150");

  if (state.logsMode === "sessions") {
    thead.innerHTML = `
      <tr>
        <th>Человек</th>
        <th>Зашёл в сеть</th>
        <th>Вышел из сети</th>
        <th>Длительность</th>
      </tr>
    `;
    const data = await api(`/api/sessions?${params.toString()}`);
    if (!data.items.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="empty-cell">Сессий онлайна пока нет</td></tr>`;
      return;
    }
    tbody.innerHTML = data.items
      .map((item) => {
        const endCell = item.is_active
          ? `<span class="status-tag tag-online">Сейчас в сети</span>`
          : escapeHtml(formatDateTime(item.ended_at));
        const who = item.username ? `${escapeHtml(item.user_label)} <span class="muted">(@${escapeHtml(item.username)})</span>` : escapeHtml(item.user_label);
        return `
          <tr>
            <td>${who}</td>
            <td>${escapeHtml(formatDateTime(item.started_at))}</td>
            <td>${endCell}</td>
            <td><strong>${escapeHtml(formatDuration(item.duration_seconds))}</strong></td>
          </tr>
        `;
      })
      .join("");
  } else {
    if (statusFilter) params.set("status", statusFilter);
    thead.innerHTML = `
      <tr>
        <th>Время события</th>
        <th>Человек</th>
        <th>Статус</th>
        <th>Источник</th>
        <th>Примечание</th>
      </tr>
    `;
    const data = await api(`/api/logs?${params.toString()}`);
    if (!data.items.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">Событий в журнале пока нет</td></tr>`;
      return;
    }
    tbody.innerHTML = data.items
      .map((item) => {
        const tagClass =
          item.status === "online" ? "tag-online" : item.status === "offline" ? "tag-offline" : "tag-warn";
        const statusText = STATUS_LABELS[item.status] || item.status;
        const srcText = SOURCE_LABELS[item.source] || item.source;
        const who = item.username ? `${escapeHtml(item.user_label)} <span class="muted">(@${escapeHtml(item.username)})</span>` : escapeHtml(item.user_label);
        return `
          <tr>
            <td>${escapeHtml(formatDateTime(item.event_time))}</td>
            <td>${who}</td>
            <td><span class="status-tag ${tagClass}">${escapeHtml(statusText)}</span></td>
            <td>${escapeHtml(srcText)}</td>
            <td class="muted">${escapeHtml(item.note || "—")}</td>
          </tr>
        `;
      })
      .join("");
  }
}

async function refreshAll() {
  await loadAuthStatus();
  await loadUsers();
  await Promise.all([loadChart(), loadLogs()]);
}

// ---- WebSocket Live Sync ----

function connectWebSocket() {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${window.location.host}/ws`);
  state.ws = ws;

  ws.onmessage = async () => {
    await refreshAll();
  };
  ws.onclose = () => {
    setTimeout(connectWebSocket, 3000);
  };
}

// ---- Event Listeners ----

function setupListeners() {
  // Add user
  document.getElementById("addUserForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("addUserError");
    errEl.classList.add("hidden");
    const identifier = document.getElementById("userIdentifier").value.trim();
    const displayName = document.getElementById("userDisplayName").value.trim();
    if (!identifier) return;

    try {
      const created = await api("/api/users", {
        method: "POST",
        body: JSON.stringify({ identifier, display_name: displayName || null }),
      });
      document.getElementById("userIdentifier").value = "";
      document.getElementById("userDisplayName").value = "";
      state.selectedUserId = created.id;
      await refreshAll();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  // User list clicks (select / toggle / delete)
  document.getElementById("usersList").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-action]");
    if (btn) {
      e.stopPropagation();
      const id = Number(btn.dataset.id);
      const action = btn.dataset.action;
      if (action === "delete") {
        if (!confirm("Удалить этого человека и всю его историю онлайна?")) return;
        await api(`/api/users/${id}`, { method: "DELETE" });
        await refreshAll();
      } else if (action === "toggle") {
        const isActive = btn.dataset.active === "1";
        await api(`/api/users/${id}`, {
          method: "PATCH",
          body: JSON.stringify({ is_active: !isActive }),
        });
        await refreshAll();
      }
      return;
    }

    const card = e.target.closest(".user-item[data-user-id]");
    if (card) {
      state.selectedUserId = Number(card.dataset.userId);
      renderUsers();
      await loadChart();
    }
  });

  // Period buttons
  document.getElementById("periodButtons").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-days]");
    if (!btn) return;
    document.querySelectorAll("#periodButtons .seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.periodDays = Number(btn.dataset.days);
    await loadChart();
  });

  document.getElementById("chartDateInput").addEventListener("change", async (e) => {
    state.chartDate = e.target.value;
    await loadChart();
  });

  // Logs mode & filters
  document.getElementById("logsModeButtons").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-mode]");
    if (!btn) return;
    document.querySelectorAll("#logsModeButtons .seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.logsMode = btn.dataset.mode;
    document.getElementById("logStatusFilter").classList.toggle("hidden", state.logsMode !== "logs");
    await loadLogs();
  });

  document.getElementById("logUserFilter").addEventListener("change", loadLogs);
  document.getElementById("logStatusFilter").addEventListener("change", loadLogs);

  document.getElementById("btnExportCsv").addEventListener("click", () => {
    const uid = document.getElementById("logUserFilter").value;
    const url = `/api/export/csv?mode=${encodeURIComponent(state.logsMode)}${uid ? `&user_id=${encodeURIComponent(uid)}` : ""}`;
    window.open(url, "_blank");
  });

  document.getElementById("btnPollNow").addEventListener("click", async () => {
    try {
      await api("/api/telegram/poll", { method: "POST" });
      await refreshAll();
    } catch (err) {
      alert(err.message);
    }
  });

  // Auth modal
  document.getElementById("btnOpenAuthModal").addEventListener("click", openAuthModal);
  document.getElementById("btnCloseAuthModal").addEventListener("click", closeAuthModal);
  document.getElementById("authModal").addEventListener("click", (e) => {
    if (e.target.id === "authModal") closeAuthModal();
  });

  document.getElementById("tgConfigForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const api_id = Number(document.getElementById("cfgApiId").value);
    const api_hash = document.getElementById("cfgApiHash").value.trim();
    const phone = document.getElementById("cfgPhone").value.trim();
    const poll_interval_sec = Number(document.getElementById("cfgPollInterval").value) || 20;

    state.authStatus = await api("/api/telegram/configure", {
      method: "POST",
      body: JSON.stringify({ api_id, api_hash, phone, poll_interval_sec }),
    });
    renderAuthStatus();
    if (state.authStatus.state === "connected") {
      closeAuthModal();
      await refreshAll();
    }
  });

  document.getElementById("tgCodeForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const code = document.getElementById("cfgCode").value.trim();
    state.authStatus = await api("/api/telegram/code", {
      method: "POST",
      body: JSON.stringify({ code }),
    });
    renderAuthStatus();
    if (state.authStatus.state === "connected") {
      document.getElementById("cfgCode").value = "";
      closeAuthModal();
      await refreshAll();
    }
  });

  document.getElementById("tgPasswordForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const password = document.getElementById("cfgPassword").value;
    state.authStatus = await api("/api/telegram/password", {
      method: "POST",
      body: JSON.stringify({ password }),
    });
    renderAuthStatus();
    if (state.authStatus.state === "connected") {
      document.getElementById("cfgPassword").value = "";
      closeAuthModal();
      await refreshAll();
    }
  });

  document.getElementById("btnLogoutTg").addEventListener("click", async () => {
    if (!confirm("Выйти из текущего аккаунта Telegram?")) return;
    state.authStatus = await api("/api/telegram/logout", { method: "POST" });
    renderAuthStatus();
  });

  // Tooltip for timeline segments and bar chart
  const tooltip = document.getElementById("chartTooltip");
  document.addEventListener("mousemove", (e) => {
    const target = e.target.closest("[data-tip]");
    if (!target) {
      tooltip.classList.add("hidden");
      return;
    }
    tooltip.textContent = target.dataset.tip;
    tooltip.style.left = `${Math.min(window.innerWidth - 260, e.clientX + 12)}px`;
    tooltip.style.top = `${Math.max(8, e.clientY - 34)}px`;
    tooltip.classList.remove("hidden");
  });
}

(async function init() {
  setupListeners();
  await refreshAll();
  connectWebSocket();
  // Periodic UI refresh so active live sessions tick forward cleanly
  setInterval(() => {
    refreshAll().catch(() => {});
  }, 15000);
})();
