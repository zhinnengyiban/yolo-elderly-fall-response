const state = {
  token: sessionStorage.getItem("fall_token") || null,
  user: null,
  elders: [],
  events: [],
  selectedEventId: null,
  currentDetail: null,
  refreshTimer: null,
  snapshotUrl: null,
};

const EVENT_STATUS = {
  SUSPECTED: "疑似事件",
  AWAITING_RESPONSE: "等待语音确认",
  DOWNGRADED: "已降级",
  ALARMING: "告警中",
  CLOSED: "已关闭",
};
const ALERT_STATUS = {
  PENDING: "待通知",
  NOTIFIED: "待接警",
  ACKNOWLEDGED: "已接警",
  ESCALATED: "已升级社区",
  CLOSED: "已关闭",
  CANCELLED: "已取消",
};
const ORDER_STATUS = {
  PENDING: "待接单",
  ACCEPTED: "已接单",
  ARRIVED: "已到场",
  IN_PROGRESS: "处置中",
  COMPLETED: "已完成",
  CANCELLED: "已取消",
};
const VOICE_TEXT = {
  SAFE: "报平安",
  HELP: "主动呼救",
  NO_RESPONSE: "超时无应答",
  MANUAL_CANCEL: "手动取消",
};
const ROLE_TEXT = { ADMIN: "管理员", FAMILY: "家属", COMMUNITY: "社区人员" };
const ALERT_LEVEL = { FAMILY: "家属", COMMUNITY: "社区" };

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function formatTime(value) {
  if (!value) return "—";
  const text = /Z$|[+-]\d{2}:\d{2}$/.test(value) ? value : `${value}Z`;
  const date = new Date(text);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { hour12: false });
}

function badge(text, kind = "") {
  return `<span class="badge ${kind}">${escapeHtml(text)}</span>`;
}

function eventBadge(status) {
  const kind = status === "CLOSED" ? "good" : status === "ALARMING" ? "danger" : status === "DOWNGRADED" ? "" : "warn";
  return badge(EVENT_STATUS[status] || status, kind);
}

function alertBadge(status) {
  const kind = status === "ACKNOWLEDGED" || status === "CLOSED" ? "good" : status === "ESCALATED" ? "danger" : "warn";
  return badge(ALERT_STATUS[status] || status, kind);
}

function orderBadge(status) {
  const kind = status === "COMPLETED" ? "good" : status === "CANCELLED" ? "" : "blue";
  return badge(ORDER_STATUS[status] || status, kind);
}

function showToast(message, kind = "") {
  const el = $("toast");
  el.textContent = message;
  el.className = `toast ${kind}`;
  el.classList.remove("hidden");
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function api(path, options = {}) {
  const method = options.method || "GET";
  const headers = { ...(options.headers || {}) };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  const fetchOptions = { method, headers };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    fetchOptions.body = JSON.stringify(options.body);
  }
  const response = await fetch(path, fetchOptions);
  if (response.status === 401) {
    clearSession();
    showLogin("登录已过期，请重新登录");
    throw new Error("登录已过期，请重新登录");
  }
  if (!response.ok) {
    let message = `请求失败（${response.status}）`;
    try {
      const data = await response.json();
      if (data && data.message) message = data.message;
    } catch (_) {
      /* use default message */
    }
    throw new Error(message);
  }
  return response;
}

async function apiJson(path, options = {}) {
  const response = await api(path, options);
  return response.json();
}

function showLogin(message = "") {
  $("app-view").classList.add("hidden");
  $("login-view").classList.remove("hidden");
  const error = $("login-error");
  if (message) {
    error.textContent = message;
    error.classList.remove("hidden");
  } else {
    error.classList.add("hidden");
  }
  if (state.refreshTimer) {
    clearInterval(state.refreshTimer);
    state.refreshTimer = null;
  }
}

function clearSession() {
  state.token = null;
  state.user = null;
  state.events = [];
  state.currentDetail = null;
  state.selectedEventId = null;
  sessionStorage.removeItem("fall_token");
  sessionStorage.removeItem("fall_user");
  if (state.snapshotUrl) {
    URL.revokeObjectURL(state.snapshotUrl);
    state.snapshotUrl = null;
  }
}

async function showApp() {
  $("login-view").classList.add("hidden");
  $("app-view").classList.remove("hidden");
  $("user-label").textContent = `${state.user.display_name} · ${ROLE_TEXT[state.user.role] || state.user.role}`;
  $("create-box").classList.toggle("hidden", state.user.role !== "ADMIN");
  $("events-subtitle").textContent =
    state.user.role === "FAMILY"
      ? "仅显示当前账号关联老人的事件"
      : "点击事件查看语音确认、告警和工单";
  await loadElders();
  await refreshAll();
  if (state.refreshTimer) clearInterval(state.refreshTimer);
  state.refreshTimer = setInterval(() => {
    if (state.token) refreshAll().catch(() => {});
  }, 5000);
}

async function loadElders() {
  state.elders = await apiJson("/api/v1/elders");
  const select = $("create-elder");
  select.innerHTML = state.elders
    .map((elder) => `<option value="${elder.id}">${escapeHtml(elder.name)}（ID ${elder.id}）</option>`)
    .join("");
}

async function refreshAll() {
  const [summary, events] = await Promise.all([
    apiJson("/api/v1/dashboard/summary"),
    apiJson("/api/v1/events?limit=200"),
  ]);
  state.events = events;
  renderDashboard(summary);
  renderEventList();
  if (state.selectedEventId != null && events.some((item) => item.id === state.selectedEventId)) {
    await loadDetail(state.selectedEventId);
  } else if (state.selectedEventId != null) {
    state.selectedEventId = null;
    state.currentDetail = null;
    renderEmptyDetail();
  }
}

function renderDashboard(summary) {
  const eventsBy = summary.events_by_status || {};
  const pendingEvents = (eventsBy.AWAITING_RESPONSE || 0) + (eventsBy.ALARMING || 0);
  const ordersBy = summary.work_orders_by_status || {};
  $("stat-events").textContent = summary.events_total ?? 0;
  $("stat-pending-events").textContent = pendingEvents;
  $("stat-alerts").textContent = summary.alerts_total ?? 0;
  $("stat-pending-orders").textContent = (ordersBy.PENDING || 0) + (ordersBy.ACCEPTED || 0) + (ordersBy.ARRIVED || 0) + (ordersBy.IN_PROGRESS || 0);
  $("stat-true-fall").textContent = summary.true_fall ?? 0;
  $("stat-false-alarm").textContent = summary.false_alarm ?? 0;
  $("stat-false-rate").textContent = summary.false_alarm_rate == null ? "—" : `${(summary.false_alarm_rate * 100).toFixed(1)}%`;
  $("stat-ack").textContent = summary.average_ack_seconds == null ? "—" : `${Number(summary.average_ack_seconds).toFixed(1)}s`;
}

function renderEventList() {
  const list = $("event-list");
  if (!state.events.length) {
    list.innerHTML = `<div class="empty-state"><div class="empty-icon">—</div><p>暂无跌倒事件</p></div>`;
    return;
  }
  const elderMap = Object.fromEntries(state.elders.map((elder) => [elder.id, elder.name]));
  list.innerHTML = state.events
    .map((event) => {
      const active = event.id === state.selectedEventId ? "active" : "";
      return `<button class="event-item ${active}" data-event-id="${event.id}">
        <div class="event-item-top">
          <span class="event-id">事件 #${event.id}</span>
          ${eventBadge(event.status)}
        </div>
        <div class="event-meta">${formatTime(event.detected_at)} · ${escapeHtml(elderMap[event.elder_id] || `老人 #${event.elder_id}`)}</div>
        <div class="event-meta">检测置信度 ${event.model_confidence == null ? "—" : escapeHtml(event.model_confidence)} · 规则 ${escapeHtml(event.rule_version || "—")}</div>
      </button>`;
    })
    .join("");
}

function renderEmptyDetail() {
  $("detail-empty").classList.remove("hidden");
  $("detail-content").classList.add("hidden");
  $("detail-content").innerHTML = "";
}

function canAcknowledge(alert) {
  if (!state.user) return false;
  if (state.user.role === "ADMIN") return true;
  if (alert.level === "FAMILY") return state.user.role === "FAMILY";
  if (alert.level === "COMMUNITY") return state.user.role === "COMMUNITY";
  return false;
}

function renderVoiceSection(detail) {
  const confirmation = detail.voice_confirmation;
  if (!confirmation) return "";
  const answered = confirmation.response_type ? VOICE_TEXT[confirmation.response_type] || confirmation.response_type : "等待应答";
  const admin = state.user && state.user.role === "ADMIN";
  const actions = [];
  if (detail.status === "AWAITING_RESPONSE" && admin) {
    actions.push(
      ["SAFE", "报平安", "primary"],
      ["HELP", "主动呼救", "danger"],
      ["MANUAL_CANCEL", "手动取消", ""],
      ["NO_RESPONSE", "超时无应答（截止后）", ""],
    );
  }
  const buttons = actions.length
    ? `<div class="detail-actions">${actions
        .map(([value, label, kind]) => `<button class="action-btn ${kind}" data-action="voice" data-value="${value}">${label}</button>`)
        .join("")}</div>`
    : detail.status === "AWAITING_RESPONSE"
      ? `<p class="muted" style="margin-top:10px">等待设备端语音确认；演示时请使用管理员账号模拟。截止时间后仍无应答，后台会自动告警。</p>`
      : "";
  return `<section class="detail-section">
    <h3>语音确认</h3>
    <div class="kv-grid">
      <div><span>当前结果</span><span>${escapeHtml(answered)}</span></div>
      <div><span>截止时间</span><span>${formatTime(confirmation.deadline_at)}</span></div>
      <div><span>询问时间</span><span>${formatTime(confirmation.asked_at)}</span></div>
      <div><span>应答时间</span><span>${formatTime(confirmation.responded_at)}</span></div>
    </div>
    ${confirmation.transcript ? `<div class="note-text">语音文本：${escapeHtml(confirmation.transcript)}</div>` : ""}
    ${buttons}
  </section>`;
}

function renderAlertsSection(detail) {
  const alerts = detail.alerts || [];
  if (!alerts.length) {
    return `<section class="detail-section"><h3>告警</h3><p class="empty-inline">当前没有告警；老人报平安或手动取消时不会通知家属。</p></section>`;
  }
  const html = alerts
    .map((alert) => {
      const actions = [];
      if ((alert.status === "NOTIFIED" || alert.status === "ESCALATED") && canAcknowledge(alert)) {
        actions.push(`<button class="action-btn primary" data-action="ack" data-alert-id="${alert.id}">接警并生成工单</button>`);
      }
      if (state.user && state.user.role === "ADMIN" && alert.status === "NOTIFIED" && alert.level === "FAMILY") {
        actions.push(`<button class="action-btn danger" data-action="escalate" data-alert-id="${alert.id}">升级社区</button>`);
      }
      return `<div class="review-item">
        <div><strong>告警 #${alert.id}</strong> · ${escapeHtml(ALERT_LEVEL[alert.level] || alert.level)} · ${alertBadge(alert.status)}</div>
        <div style="margin-top:6px">通知时间：${formatTime(alert.notified_at)} · 接警时间：${formatTime(alert.acknowledged_at)} · 升级时间：${formatTime(alert.escalated_at)}</div>
        ${actions.length ? `<div class="detail-actions">${actions.join("")}</div>` : ""}
      </div>`;
    })
    .join("");
  return `<section class="detail-section"><h3>告警</h3><div class="review-list">${html}</div></section>`;
}

function renderOrderSection(detail) {
  const order = detail.work_order;
  if (!order) {
    return `<section class="detail-section"><h3>处置工单</h3><p class="empty-inline">接警后会自动生成处置工单。</p></section>`;
  }
  const actions = [];
  const disabled = "";
  if (order.status === "PENDING") {
    actions.push(`<button class="action-btn primary" data-action="order" data-order-id="${order.id}" data-order-action="accept">接单</button>`);
    actions.push(`<button class="action-btn danger" data-action="cancel-order" data-order-id="${order.id}">取消工单</button>`);
  } else if (order.status === "ACCEPTED") {
    actions.push(`<button class="action-btn primary" data-action="order" data-order-id="${order.id}" data-order-action="arrive">确认到场</button>`);
    actions.push(`<button class="action-btn danger" data-action="cancel-order" data-order-id="${order.id}">取消工单</button>`);
  } else if (order.status === "ARRIVED") {
    actions.push(`<button class="action-btn primary" data-action="order" data-order-id="${order.id}" data-order-action="start">开始处置</button>`);
  } else if (order.status === "IN_PROGRESS") {
    actions.push(`<button class="action-btn primary" data-action="complete-order" data-order-id="${order.id}">完成处置</button>`);
  }
  return `<section class="detail-section">
    <h3>处置工单 ${orderBadge(order.status)}</h3>
    <div class="kv-grid">
      <div><span>工单号</span><span>${escapeHtml(order.order_no)}</span></div>
      <div><span>处理人 ID</span><span>${order.assignee_id ?? "—"}</span></div>
      <div><span>接单时间</span><span>${formatTime(order.accepted_at)}</span></div>
      <div><span>到场时间</span><span>${formatTime(order.arrived_at)}</span></div>
      <div><span>开始处置</span><span>${formatTime(order.started_at)}</span></div>
      <div><span>完成时间</span><span>${formatTime(order.completed_at)}</span></div>
      <div><span>接单耗时</span><span>${order.response_seconds == null ? "—" : `${order.response_seconds} 秒`}</span></div>
      <div><span>创建时间</span><span>${formatTime(order.created_at)}</span></div>
    </div>
    ${order.result_note ? `<div class="note-text">处置结果：${escapeHtml(order.result_note)}</div>` : ""}
    ${order.cancel_reason ? `<div class="note-text">取消原因：${escapeHtml(order.cancel_reason)}</div>` : ""}
    ${actions.length ? `<div class="detail-actions">${actions.join("")}</div>` : ""}
  </section>`;
}

function renderReviewSection(detail) {
  const reviews = detail.reviews || [];
  const list = reviews.length
    ? `<div class="review-list">${reviews.map((review) => `<div class="review-item"><strong>${review.verdict === "TRUE_FALL" ? "真跌倒" : "误报"}</strong> · ${formatTime(review.reviewed_at)}${review.note ? ` · ${escapeHtml(review.note)}` : ""}</div>`).join("")}</div>`
    : `<p class="empty-inline">尚未人工复核。</p>`;
  return `<section class="detail-section">
    <h3>人工复核</h3>
    ${list}
    <div class="detail-actions">
      <button class="action-btn primary" data-action="review" data-verdict="TRUE_FALL">确认真跌倒</button>
      <button class="action-btn" data-action="review" data-verdict="FALSE_ALARM">标记误报</button>
    </div>
  </section>`;
}

function renderDetail(detail) {
  const elder = state.elders.find((item) => item.id === detail.elder_id);
  const snapshotHtml = detail.snapshot_path
    ? `<div class="snapshot-box" id="snapshot-box"><div class="snapshot-placeholder">正在加载报警截图…</div></div>`
    : `<div class="snapshot-box"><div class="snapshot-placeholder">该事件没有保存截图</div></div>`;
  $("detail-empty").classList.add("hidden");
  const content = $("detail-content");
  content.classList.remove("hidden");
  content.innerHTML = `
    <div class="detail-header">
      <div>
        <h2>事件 #${detail.id} ${eventBadge(detail.status)}</h2>
        <div class="detail-sub">${escapeHtml(elder ? elder.name : `老人 #${detail.elder_id}`)} · 检测时间 ${formatTime(detail.detected_at)}</div>
      </div>
      <div class="detail-sub">模型置信度 ${detail.model_confidence == null ? "—" : escapeHtml(detail.model_confidence)}</div>
    </div>
    ${snapshotHtml}
    ${renderVoiceSection(detail)}
    ${renderAlertsSection(detail)}
    ${renderOrderSection(detail)}
    ${renderReviewSection(detail)}
  `;
  if (detail.snapshot_path) loadSnapshot(detail.id);
}

async function loadSnapshot(eventId) {
  const box = $("snapshot-box");
  if (!box) return;
  try {
    const response = await api(`/api/v1/events/${eventId}/snapshot`);
    const blob = await response.blob();
    if (state.snapshotUrl) URL.revokeObjectURL(state.snapshotUrl);
    state.snapshotUrl = URL.createObjectURL(blob);
    if (!box.isConnected) return;
    box.innerHTML = `<img src="${state.snapshotUrl}" alt="报警时刻截图">`;
  } catch (error) {
    if (box.isConnected) box.innerHTML = `<div class="snapshot-placeholder">截图无法加载</div>`;
  }
}

async function loadDetail(eventId) {
  const detail = await apiJson(`/api/v1/events/${eventId}`);
  state.currentDetail = detail;
  renderDetail(detail);
}

async function handleLogin(event) {
  event.preventDefault();
  const username = $("username").value.trim();
  const password = $("password").value;
  const errorBox = $("login-error");
  errorBox.classList.add("hidden");
  try {
    const response = await fetch("/api/v1/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.message || "登录失败");
    }
    const data = await response.json();
    state.token = data.access_token;
    state.user = data.user;
    sessionStorage.setItem("fall_token", state.token);
    sessionStorage.setItem("fall_user", JSON.stringify(state.user));
    await showApp();
  } catch (error) {
    errorBox.textContent = error.message || "登录失败";
    errorBox.classList.remove("hidden");
  }
}

async function handleDetailAction(button) {
  const action = button.dataset.action;
  try {
    if (action === "voice") {
      const value = button.dataset.value;
      await apiJson(`/api/v1/events/${state.selectedEventId}/voice-response`, {
        method: "POST",
        body: { response_type: value },
      });
      showToast(`已提交：${VOICE_TEXT[value] || value}`, "success");
    } else if (action === "ack") {
      const alertId = button.dataset.alertId;
      await apiJson(`/api/v1/alerts/${alertId}/acknowledge`, { method: "POST" });
      showToast("已接警并生成工单", "success");
    } else if (action === "escalate") {
      const alertId = button.dataset.alertId;
      await apiJson(`/api/v1/alerts/${alertId}/escalate`, { method: "POST" });
      showToast("已升级社区", "success");
    } else if (action === "order") {
      const orderId = button.dataset.orderId;
      const orderAction = button.dataset.orderAction;
      await apiJson(`/api/v1/work-orders/${orderId}/${orderAction}`, { method: "POST" });
      showToast(`工单已更新：${ORDER_STATUS[orderAction.toUpperCase()] || orderAction}`, "success");
    } else if (action === "complete-order") {
      const orderId = button.dataset.orderId;
      const note = window.prompt("请填写处置结果（必填）：", "");
      if (note === null) return;
      await apiJson(`/api/v1/work-orders/${orderId}/complete`, {
        method: "POST",
        body: { note: note.trim() },
      });
      showToast("处置完成，事件已关闭", "success");
    } else if (action === "cancel-order") {
      const orderId = button.dataset.orderId;
      const reason = window.prompt("请填写取消原因（必填）：", "");
      if (reason === null) return;
      await apiJson(`/api/v1/work-orders/${orderId}/cancel`, {
        method: "POST",
        body: { note: reason.trim() },
      });
      showToast("工单已取消", "success");
    } else if (action === "review") {
      const verdict = button.dataset.verdict;
      const note = window.prompt("人工复核备注（可选）：", "");
      if (note === null) return;
      await apiJson(`/api/v1/events/${state.selectedEventId}/review`, {
        method: "POST",
        body: { verdict, note: note.trim() },
      });
      showToast("复核结果已保存", "success");
    }
    await refreshAll();
  } catch (error) {
    showToast(error.message || "操作失败", "error");
  }
}

async function boot() {
  $("login-form").addEventListener("submit", handleLogin);
  $("logout-btn").addEventListener("click", () => {
    clearSession();
    showLogin();
  });
  $("refresh-btn").addEventListener("click", () => refreshAll().catch((error) => showToast(error.message, "error")));
  $("event-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-event-id]");
    if (!button) return;
    const eventId = Number(button.dataset.eventId);
    state.selectedEventId = eventId;
    renderEventList();
    loadDetail(eventId).catch((error) => showToast(error.message, "error"));
  });
  $("detail-content").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-action]");
    if (button) handleDetailAction(button);
  });
  $("create-event-btn").addEventListener("click", async () => {
    try {
      const elderId = Number($("create-elder").value);
      if (!elderId) throw new Error("请选择老人");
      const event = await apiJson("/api/v1/events", {
        method: "POST",
        body: { elder_id: elderId, camera_id: null, model_confidence: 0.8, rule_version: "ui-demo" },
      });
      showToast(`已创建模拟事件 #${event.id}`, "success");
      state.selectedEventId = event.id;
      await refreshAll();
    } catch (error) {
      showToast(error.message || "创建失败", "error");
    }
  });

  if (state.token) {
    try {
      const me = await apiJson("/api/v1/auth/me");
      state.user = me;
      await showApp();
    } catch (_) {
      clearSession();
      showLogin();
    }
  } else {
    showLogin();
  }
}

boot();
