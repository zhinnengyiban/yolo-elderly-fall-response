const state = {
  token: sessionStorage.getItem("fall_token") || null,
  user: null,
  elders: [],
  events: [],
  cameras: [],
  users: [],
  guardians: [],
  contacts: [],
  editingCameraId: null,
  cameraActionId: null,
  previewCameraId: null,
  voiceConfirmingEventId: null,
  editingUserId: null,
  editingElderId: null,
  editingContactId: null,
  manageSection: "devices",
  selectedEventId: null,
  currentDetail: null,
  refreshTimer: null,
  refreshPromise: null,
  refreshQueued: false,
  versionCheckPromise: null,
  updateVersion: null,
  eventsLoaded: false,
  eventPollTimer: null,
  previewTimer: null,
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
const CAMERA_STATUS_TEXT = { ONLINE: "在线", OFFLINE: "离线", DISABLED: "已停用" };
const CAMERA_DETECTION_TEXT = {
  STARTING: "启动中",
  RUNNING: "检测中",
  STOPPING: "停止中",
  STOPPED: "已停止",
  FAILED: "启动失败",
  EXTERNAL: "外部进程运行",
  DISABLED: "已停用",
};
const ROOM_TEXT = { LIVING_ROOM: "客厅", BEDROOM: "卧室", OTHER: "其他" };
const GENDER_TEXT = { MALE: "男", FEMALE: "女", UNKNOWN: "未知" };
const LIVING_TEXT = { ALONE: "独居", FAMILY: "与家人同住", COMMUNITY: "社区照护" };
const CHANNEL_TEXT = { IN_APP: "站内", SMS: "短信（仅配置）", PHONE: "电话（仅配置）" };

const $ = (id) => document.getElementById(id);
const previewRuntime = {
  controller: null,
  loading: false,
  cameraId: null,
  hasFrame: false,
  misses: 0,
  interrupted: false,
};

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

function cameraStatusBadge(status) {
  const kind = status === "ONLINE" ? "good" : status === "DISABLED" ? "danger" : "warn";
  return badge(CAMERA_STATUS_TEXT[status] || status, kind);
}

function cameraDetectionBadge(state) {
  const kind =
    state === "RUNNING"
      ? "good"
      : state === "FAILED" || state === "DISABLED"
        ? "danger"
        : state === "EXTERNAL"
          ? "blue"
          : state === "STARTING" || state === "STOPPING"
            ? "warn"
            : "";
  return badge(CAMERA_DETECTION_TEXT[state] || state || "未控制", kind);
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
  if (state.previewTimer) {
    clearInterval(state.previewTimer);
    state.previewTimer = null;
  }
  if (state.eventPollTimer) {
    clearInterval(state.eventPollTimer);
    state.eventPollTimer = null;
  }
  state.versionCheckPromise = null;
  cancelPreviewRequest();
}

function clearSession() {
  state.token = null;
  state.user = null;
  state.events = [];
  state.cameras = [];
  state.users = [];
  state.guardians = [];
  state.contacts = [];
  state.editingCameraId = null;
  state.cameraActionId = null;
  state.previewCameraId = null;
  state.voiceConfirmingEventId = null;
  state.editingUserId = null;
  state.editingElderId = null;
  state.editingContactId = null;
  state.manageSection = "devices";
  state.currentDetail = null;
  state.selectedEventId = null;
  state.updateVersion = null;
  state.eventsLoaded = false;
  state.refreshQueued = false;
  state.versionCheckPromise = null;
  cancelPreviewRequest();
  previewRuntime.cameraId = null;
  previewRuntime.interrupted = false;
  resetPreviewSurface();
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
  $("view-tabs").classList.toggle("hidden", state.user.role !== "ADMIN");
  await loadElders();
  if (state.user.role === "ADMIN") {
    resetCameraForm();
    resetUserForm();
    resetElderForm();
    resetContactForm();
  }
  await refreshAll();
  await showView("events");
  showManageSection("devices");
  if (state.refreshTimer) clearInterval(state.refreshTimer);
  state.refreshTimer = setInterval(() => {
    if (!state.token) return;
    refreshAll().catch(() => {});
    if (
      state.user &&
      state.user.role === "ADMIN" &&
      !$("manage-view").classList.contains("hidden") &&
      state.manageSection === "devices" &&
      state.cameraActionId == null
    ) {
      refreshCameraList().catch(() => {});
    }
  }, 5000);
  if (state.previewTimer) clearInterval(state.previewTimer);
  state.previewTimer = null;
  if (state.user.role === "ADMIN") {
    state.previewTimer = setInterval(() => {
      refreshLivePreview().catch(() => {});
    }, 250);
  }
  if (state.eventPollTimer) clearInterval(state.eventPollTimer);
  state.eventPollTimer = setInterval(() => {
    if (state.token) pollEventChanges().catch(() => {});
  }, 1000);
}

async function loadElders() {
  state.elders = await apiJson("/api/v1/elders");
  const options = state.elders
    .map((elder) => `<option value="${elder.id}">${escapeHtml(elder.name)}（ID ${elder.id}）</option>`)
    .join("");
  for (const id of ["create-elder", "camera-elder", "guardian-elder", "contact-elder"]) {
    const select = $(id);
    if (!select) continue;
    const previous = select.value;
    select.innerHTML = options;
    if ([...select.options].some((option) => option.value === previous)) {
      select.value = previous;
    }
    if (!select.value && state.elders.length) {
      select.value = String(state.elders[0].id);
    }
  }
}

async function showView(view) {
  if (view === "manage" && (!state.user || state.user.role !== "ADMIN")) return;
  $("events-view").classList.toggle("hidden", view !== "events");
  $("manage-view").classList.toggle("hidden", view !== "manage");
  $("tab-events").classList.toggle("active", view === "events");
  $("tab-manage").classList.toggle("active", view === "manage");
  if (view !== "manage") cancelPreviewRequest();
  if (view === "manage") {
    showManageSection(state.manageSection);
    await loadManageData();
  }
}

function showManageSection(section) {
  const people = section === "people";
  state.manageSection = people ? "people" : "devices";
  $("manage-devices").classList.toggle("hidden", people);
  $("manage-people").classList.toggle("hidden", !people);
  $("manage-tab-devices").classList.toggle("active", !people);
  $("manage-tab-people").classList.toggle("active", people);
  if (people) cancelPreviewRequest();
}

async function loadManageData() {
  if (!state.user || state.user.role !== "ADMIN") return;
  await loadElders();
  const [cameras, users] = await Promise.all([
    apiJson("/api/v1/cameras"),
    apiJson("/api/v1/users"),
  ]);
  state.cameras = cameras;
  state.users = users;
  populatePreviewSelect();
  populateGuardianUserSelect();
  renderCameraList();
  renderUserList();
  renderElderList();
  await Promise.all([loadGuardians(), loadContacts()]);
}

async function refreshCameraList() {
  if (!state.user || state.user.role !== "ADMIN") return;
  state.cameras = await apiJson("/api/v1/cameras");
  populatePreviewSelect();
  renderCameraList();
}

function cancelPreviewRequest() {
  if (previewRuntime.controller) {
    previewRuntime.controller.abort();
    previewRuntime.controller = null;
  }
  previewRuntime.loading = false;
}

function setPreviewIdle(message, status = "") {
  const placeholder = $("camera-preview-placeholder");
  const live = $("camera-preview-live");
  if (live) live.classList.add("hidden");
  if (placeholder) {
    placeholder.textContent = message;
    placeholder.classList.remove("hidden");
  }
  const statusEl = $("camera-preview-status");
  if (statusEl) statusEl.textContent = status || message;
}

function resetPreviewSurface(message = "请先启动摄像头检测，再查看实时画面", status = "等待检测画面") {
  const canvas = $("camera-preview-canvas");
  if (canvas) {
    const context = canvas.getContext("2d");
    if (context) context.clearRect(0, 0, canvas.width, canvas.height);
    canvas.width = 0;
    canvas.height = 0;
    canvas.classList.add("hidden");
  }
  previewRuntime.hasFrame = false;
  previewRuntime.misses = 0;
  setPreviewIdle(message, status);
}

function markPreviewInterrupted(camera, detectionText) {
  const first = !previewRuntime.interrupted;
  previewRuntime.interrupted = true;
  resetPreviewSurface("实时画面中断，正在重连…", `${camera.name} · 画面中断`);
  if (first) {
    showToast("摄像头实时画面中断，正在尝试重连", "error");
  }
}

function previewIdleMessage(camera) {
  if (camera.detection_state === "EXTERNAL") {
    return "该检测由终端中的工作进程启动，页面暂不提供实时画面。";
  }
  if (camera.detection_state === "DISABLED") return "摄像头已停用，不能查看实时画面。";
  if (camera.detection_state === "FAILED") return "摄像头检测启动失败，实时画面不可用。";
  return "请先启动摄像头检测，再查看实时画面。";
}

function populatePreviewSelect() {
  const select = $("camera-preview-select");
  if (!select) return;
  if (!state.cameras.length) {
    select.innerHTML = `<option value="">暂无摄像头</option>`;
    state.previewCameraId = null;
    return;
  }
  let selectedId = state.previewCameraId;
  if (!state.cameras.some((camera) => camera.id === selectedId)) {
    const active = state.cameras.find((camera) =>
      ["RUNNING", "STARTING"].includes(camera.detection_state),
    );
    selectedId = (active || state.cameras[0]).id;
  }
  state.previewCameraId = selectedId;
  select.innerHTML = state.cameras
    .map((camera) => {
      const detectionText = CAMERA_DETECTION_TEXT[camera.detection_state] || "未检测";
      return `<option value="${camera.id}">${escapeHtml(camera.name)}（${escapeHtml(detectionText)}）</option>`;
    })
    .join("");
  select.value = String(selectedId);
}

async function refreshLivePreview() {
  if (!state.token || !state.user || state.user.role !== "ADMIN") {
    cancelPreviewRequest();
    return;
  }
  if (
    document.hidden ||
    $("manage-view").classList.contains("hidden") ||
    state.manageSection !== "devices"
  ) {
    cancelPreviewRequest();
    return;
  }
  const select = $("camera-preview-select");
  if (!select) return;
  const camera = state.cameras.find((item) => String(item.id) === select.value);
  const statusEl = $("camera-preview-status");
  if (!camera) {
    cancelPreviewRequest();
    if (previewRuntime.cameraId !== null || previewRuntime.hasFrame) {
      previewRuntime.cameraId = null;
      previewRuntime.interrupted = false;
      resetPreviewSurface("暂无摄像头", "等待检测画面");
    } else {
      setPreviewIdle("暂无摄像头", "等待检测画面");
    }
    return;
  }
  const detectionText = CAMERA_DETECTION_TEXT[camera.detection_state] || "未检测";
  const active = ["STARTING", "RUNNING"].includes(camera.detection_state);
  if (!active) {
    cancelPreviewRequest();
    if (previewRuntime.cameraId !== camera.id || previewRuntime.hasFrame) {
      previewRuntime.cameraId = camera.id;
      previewRuntime.interrupted = false;
      resetPreviewSurface(previewIdleMessage(camera), `${camera.name} · ${detectionText}`);
    } else {
      setPreviewIdle(previewIdleMessage(camera), `${camera.name} · ${detectionText}`);
    }
    return;
  }
  if (previewRuntime.cameraId !== camera.id) {
    cancelPreviewRequest();
    previewRuntime.cameraId = camera.id;
    previewRuntime.hasFrame = false;
    previewRuntime.interrupted = false;
    resetPreviewSurface("正在等待实时画面…", `${camera.name} · ${detectionText}`);
  }
  if (previewRuntime.loading) return;
  if (!previewRuntime.hasFrame) {
    const waitingText = previewRuntime.interrupted
      ? "实时画面中断，正在重连…"
      : "正在等待实时画面…";
    setPreviewIdle(waitingText, `${camera.name} · ${previewRuntime.interrupted ? "画面中断" : detectionText}`);
  }
  previewRuntime.loading = true;
  const controller = new AbortController();
  previewRuntime.controller = controller;
  try {
    const response = await fetch(`/api/v1/cameras/${camera.id}/preview-frame?t=${Date.now()}`, {
      headers: { Authorization: `Bearer ${state.token}` },
      cache: "no-store",
      signal: controller.signal,
    });
    if (response.status === 401) {
      clearSession();
      showLogin("登录已过期，请重新登录");
      return;
    }
    if (!response.ok) {
      previewRuntime.misses += 1;
      if (previewRuntime.misses >= 3 && previewRuntime.hasFrame) {
        markPreviewInterrupted(camera, detectionText);
      } else if (statusEl) {
        statusEl.textContent = `${camera.name} · 正在等待实时画面`;
      }
      return;
    }
    const blob = await response.blob();
    if (previewRuntime.controller !== controller) return;
    const bitmap = await createImageBitmap(blob);
    if (previewRuntime.controller !== controller) {
      bitmap.close();
      return;
    }
    const canvas = $("camera-preview-canvas");
    if (!canvas) {
      bitmap.close();
      return;
    }
    if (canvas.width !== bitmap.width) canvas.width = bitmap.width;
    if (canvas.height !== bitmap.height) canvas.height = bitmap.height;
    const context = canvas.getContext("2d");
    if (context) context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    canvas.classList.remove("hidden");
    const placeholder = $("camera-preview-placeholder");
    if (placeholder) placeholder.classList.add("hidden");
    const live = $("camera-preview-live");
    if (live) live.classList.remove("hidden");
    previewRuntime.hasFrame = true;
    previewRuntime.misses = 0;
    previewRuntime.interrupted = false;
    if (statusEl) statusEl.textContent = `实时画面 · ${camera.name} · ${detectionText}`;
  } catch (error) {
    if (error.name !== "AbortError") {
      previewRuntime.misses += 1;
      if (previewRuntime.misses >= 3 && previewRuntime.hasFrame) {
        markPreviewInterrupted(camera, detectionText);
      }
    }
  } finally {
    if (previewRuntime.controller === controller) {
      previewRuntime.controller = null;
      previewRuntime.loading = false;
    }
  }
}

async function loadGuardians() {
  const elderId = Number($("guardian-elder").value);
  if (!elderId) {
    state.guardians = [];
    renderGuardianList();
    return;
  }
  state.guardians = await apiJson(`/api/v1/elders/${elderId}/guardians`);
  renderGuardianList();
}

async function loadContacts() {
  const elderId = Number($("contact-elder").value);
  if (!elderId) {
    state.contacts = [];
    renderContactList();
    return;
  }
  state.contacts = await apiJson(`/api/v1/elders/${elderId}/contacts`);
  renderContactList();
}

function populateGuardianUserSelect() {
  const select = $("guardian-user");
  const previous = select.value;
  const familyUsers = state.users.filter((user) => user.role === "FAMILY" && user.is_active);
  select.innerHTML = familyUsers.length
    ? familyUsers
        .map(
          (user) =>
            `<option value="${user.id}">${escapeHtml(user.display_name)}（${escapeHtml(user.username)}）</option>`,
        )
        .join("")
    : `<option value="">暂无可用家属账号</option>`;
  if (familyUsers.some((user) => String(user.id) === previous)) select.value = previous;
}

function renderCameraList() {
  const list = $("camera-list");
  if (!state.cameras.length) {
    list.innerHTML = `<p class="empty-inline">暂无摄像头点位，可在上方新增。</p>`;
    return;
  }
  const elderMap = Object.fromEntries(state.elders.map((elder) => [elder.id, elder.name]));
  list.innerHTML = state.cameras
    .map((camera) => {
      const detectionState = camera.detection_state || "";
      const pending = state.cameraActionId === camera.id;
      let actions = "";
      if (pending) {
        actions = `<button class="action-btn" type="button" disabled>处理中…</button>`;
      } else if (detectionState === "RUNNING" || detectionState === "STARTING") {
        actions = `<button class="action-btn danger" type="button" data-action="stop-camera-detection" data-camera-id="${camera.id}">停止检测</button>`;
      } else if (detectionState === "STOPPING") {
        actions = `<button class="action-btn" type="button" disabled>停止中…</button>`;
      } else if (detectionState === "EXTERNAL") {
        actions = `<span class="muted">终端进程</span>`;
      } else if (detectionState && detectionState !== "DISABLED") {
        actions = `<button class="action-btn primary" type="button" data-action="start-camera-detection" data-camera-id="${camera.id}">启动检测</button>`;
      }
      actions += `<button class="action-btn" type="button" data-action="edit-camera" data-camera-id="${camera.id}" ${pending ? "disabled" : ""}>编辑</button>`;
      const errorNote =
        detectionState === "FAILED" && camera.detection_error
          ? `<div class="manage-error">${escapeHtml(camera.detection_error)}</div>`
          : "";
      const externalNote =
        detectionState === "EXTERNAL" ? " · 由终端工作进程启动，需在终端停止" : "";
      return `<div class="manage-item">
        <div>
          <div><strong>${escapeHtml(camera.name)}</strong> ${cameraStatusBadge(camera.status)} ${detectionState && detectionState !== "DISABLED" ? cameraDetectionBadge(detectionState) : ""}</div>
          <div class="manage-meta">${escapeHtml(elderMap[camera.elder_id] || `老人 #${camera.elder_id}`)} · ${escapeHtml(ROOM_TEXT[camera.room_type] || "未指定房间")} · 视频源：${camera.stream_url ? "已配置" : "未配置"}${camera.privacy_masked ? " · 隐私遮挡开启" : ""}${camera.detection_session_id ? ` · 检测会话 #${camera.detection_session_id}` : ""}${externalNote}</div>
          ${errorNote}
        </div>
        <div class="manage-actions">${actions}</div>
      </div>`;
    })
    .join("");
}

function renderGuardianList() {
  const list = $("guardian-list");
  if (!state.guardians.length) {
    list.innerHTML = `<p class="empty-inline">当前老人还没有绑定家属账号。</p>`;
    return;
  }
  list.innerHTML = state.guardians
    .map(
      (guardian) => `<div class="manage-item">
        <div>
          <div><strong>${escapeHtml(guardian.display_name)}</strong> <span class="muted">${escapeHtml(guardian.username)}</span>${guardian.is_primary ? ` ${badge("主要联系人", "blue")}` : ""}</div>
          <div class="manage-meta">关系：${escapeHtml(guardian.relation || "未填写")}</div>
        </div>
        <button class="action-btn danger" data-action="remove-guardian" data-user-id="${guardian.user_id}">移除</button>
      </div>`,
    )
    .join("");
}

function renderUserList() {
  const list = $("user-list");
  if (!state.users.length) {
    list.innerHTML = `<p class="empty-inline">暂无账号。</p>`;
    return;
  }
  list.innerHTML = state.users
    .map((user) => {
      const self = state.user && user.id === state.user.id;
      const roleBadge = badge(ROLE_TEXT[user.role] || user.role, user.role === "ADMIN" ? "blue" : "");
      const activeBadge = badge(user.is_active ? "启用" : "停用", user.is_active ? "good" : "");
      return `<div class="manage-item">
        <div>
          <div><strong>${escapeHtml(user.display_name)}</strong> <span class="muted">${escapeHtml(user.username)}</span> ${roleBadge} ${activeBadge}${self ? ` ${badge("当前账号")}` : ""}</div>
          <div class="manage-meta">电话：${escapeHtml(user.phone || "未填写")} · ID ${user.id}</div>
        </div>
        <button class="action-btn" data-action="edit-user" data-user-id="${user.id}">编辑</button>
      </div>`;
    })
    .join("");
}

function renderElderList() {
  const list = $("elder-list");
  if (!state.elders.length) {
    list.innerHTML = `<p class="empty-inline">暂无老人档案，可在上方新增。</p>`;
    return;
  }
  list.innerHTML = state.elders
    .map((elder) => {
      const genderText = elder.gender ? GENDER_TEXT[elder.gender] || elder.gender : "未填写";
      const livingText = elder.living_type ? LIVING_TEXT[elder.living_type] || elder.living_type : "未填写";
      return `<div class="manage-item">
        <div>
          <div><strong>${escapeHtml(elder.name)}</strong> ${badge(elder.is_active ? "在管" : "停用", elder.is_active ? "good" : "")}</div>
          <div class="manage-meta">ID ${elder.id} · 性别：${escapeHtml(genderText)} · 居住方式：${escapeHtml(livingText)} · 地址：${escapeHtml(elder.address || "未填写")}</div>
        </div>
        <button class="action-btn" data-action="edit-elder" data-elder-id="${elder.id}">编辑</button>
      </div>`;
    })
    .join("");
}

function renderContactList() {
  const list = $("contact-list");
  if (!state.contacts.length) {
    list.innerHTML = `<p class="empty-inline">当前老人还没有紧急联系人。</p>`;
    return;
  }
  list.innerHTML = state.contacts
    .map(
      (contact) => `<div class="manage-item">
        <div>
          <div><strong>${escapeHtml(contact.name)}</strong> ${badge(`优先级 ${contact.priority}`, "blue")} ${badge(contact.is_active ? "启用" : "停用", contact.is_active ? "good" : "")}</div>
          <div class="manage-meta">电话：${escapeHtml(contact.phone)} · 关系：${escapeHtml(contact.relation || "未填写")} · 渠道：${escapeHtml(CHANNEL_TEXT[contact.notify_channel] || contact.notify_channel)}</div>
        </div>
        <button class="action-btn" data-action="edit-contact" data-contact-id="${contact.id}">编辑</button>
      </div>`,
    )
    .join("");
}

function resetCameraForm() {
  $("camera-form").reset();
  $("camera-room").value = "";
  $("camera-status").value = "OFFLINE";
  $("camera-privacy").checked = false;
  if (state.elders.length) $("camera-elder").value = String(state.elders[0].id);
  state.editingCameraId = null;
  $("camera-submit").textContent = "新增摄像头";
  $("camera-cancel").classList.add("hidden");
}

function startEditCamera(cameraId) {
  const camera = state.cameras.find((item) => item.id === cameraId);
  if (!camera) return;
  state.editingCameraId = camera.id;
  $("camera-elder").value = String(camera.elder_id);
  $("camera-name").value = camera.name;
  $("camera-room").value = camera.room_type || "";
  $("camera-status").value = camera.status;
  $("camera-url").value = camera.stream_url || "";
  $("camera-privacy").checked = Boolean(camera.privacy_masked);
  $("camera-submit").textContent = "保存修改";
  $("camera-cancel").classList.remove("hidden");
}

async function handleCameraSubmit(event) {
  event.preventDefault();
  const elderId = Number($("camera-elder").value);
  const name = $("camera-name").value.trim();
  if (!elderId) throw new Error("请选择所属老人");
  if (!name) throw new Error("请填写点位名称");
  const payload = {
    elder_id: elderId,
    name,
    room_type: $("camera-room").value || null,
    stream_url: $("camera-url").value.trim() || null,
    privacy_masked: $("camera-privacy").checked ? 1 : 0,
    status: $("camera-status").value,
  };
  if (state.editingCameraId != null) {
    await apiJson(`/api/v1/cameras/${state.editingCameraId}`, { method: "PATCH", body: payload });
    showToast("摄像头已更新", "success");
  } else {
    await apiJson("/api/v1/cameras", { method: "POST", body: payload });
    showToast("摄像头已新增", "success");
  }
  resetCameraForm();
  await loadManageData();
}

async function handleGuardianSubmit(event) {
  event.preventDefault();
  const elderId = Number($("guardian-elder").value);
  const userId = Number($("guardian-user").value);
  if (!elderId) throw new Error("请选择老人");
  if (!userId) throw new Error("请选择家属账号");
  await apiJson(`/api/v1/elders/${elderId}/guardians`, {
    method: "POST",
    body: {
      user_id: userId,
      relation: $("guardian-relation").value.trim() || null,
      is_primary: $("guardian-primary").checked,
    },
  });
  showToast("监护关系已保存", "success");
  $("guardian-relation").value = "";
  $("guardian-primary").checked = false;
  await loadGuardians();
}

function resetUserForm() {
  $("user-form").reset();
  $("user-role").value = "FAMILY";
  $("user-role").disabled = false;
  $("user-active").value = "1";
  $("user-active").disabled = true;
  $("user-username").disabled = false;
  $("user-password").required = true;
  $("user-password").value = "";
  $("user-submit").textContent = "新增账号";
  $("user-cancel").classList.add("hidden");
  state.editingUserId = null;
}

function startEditUser(userId) {
  const user = state.users.find((item) => item.id === userId);
  if (!user) return;
  const editingUserId = user.id;
  state.editingUserId = editingUserId;
  $("user-username").value = user.username;
  $("user-username").disabled = true;
  $("user-display-name").value = user.display_name;
  $("user-role").value = user.role;
  $("user-active").value = String(user.is_active);
  $("user-phone").value = user.phone || "";
  $("user-password").value = "";
  $("user-password").required = false;
  const isSelf = state.user && editingUserId === state.user.id;
  $("user-role").disabled = isSelf;
  $("user-active").disabled = isSelf;
  $("user-submit").textContent = "保存修改";
  $("user-cancel").classList.remove("hidden");
}

async function handleUserSubmit(event) {
  event.preventDefault();
  const editing = state.editingUserId != null;
  const editingUserId = state.editingUserId;
  const username = $("user-username").value.trim();
  const displayName = $("user-display-name").value.trim();
  const password = $("user-password").value;
  if (!displayName) throw new Error("请填写显示名称");
  if (!editing && !username) throw new Error("请填写用户名");
  if (!editing && password.length < 6) throw new Error("新账号密码至少需要 6 位");
  if (editing && password && password.length < 6) throw new Error("新密码至少需要 6 位");

  if (editing) {
    const isSelf = state.user && editingUserId === state.user.id;
    const payload = { display_name: displayName, phone: $("user-phone").value.trim() || null };
    if (!isSelf) {
      payload.role = $("user-role").value;
      payload.is_active = Number($("user-active").value);
    }
    if (password) payload.password = password;
    const updated = await apiJson(`/api/v1/users/${editingUserId}`, { method: "PATCH", body: payload });
    if (isSelf) {
      state.user = updated;
      $("user-label").textContent = `${state.user.display_name} · ${ROLE_TEXT[state.user.role] || state.user.role}`;
    }
    showToast("账号已更新", "success");
  } else {
    await apiJson("/api/v1/users", {
      method: "POST",
      body: {
        username,
        display_name: displayName,
        role: $("user-role").value,
        password,
        phone: $("user-phone").value.trim() || null,
      },
    });
    showToast("账号已创建", "success");
  }
  resetUserForm();
  await loadManageData();
}

function resetElderForm() {
  $("elder-form").reset();
  $("elder-gender").value = "";
  $("elder-living").value = "";
  $("elder-active").value = "1";
  $("elder-active").disabled = true;
  $("elder-submit").textContent = "新增老人";
  $("elder-cancel").classList.add("hidden");
  state.editingElderId = null;
}

function startEditElder(elderId) {
  const elder = state.elders.find((item) => item.id === elderId);
  if (!elder) return;
  state.editingElderId = elder.id;
  $("elder-name").value = elder.name;
  $("elder-gender").value = elder.gender || "";
  $("elder-address").value = elder.address || "";
  $("elder-living").value = elder.living_type || "";
  $("elder-active").value = String(elder.is_active);
  $("elder-active").disabled = false;
  $("elder-submit").textContent = "保存修改";
  $("elder-cancel").classList.remove("hidden");
}

async function handleElderSubmit(event) {
  event.preventDefault();
  const name = $("elder-name").value.trim();
  if (!name) throw new Error("请填写老人姓名");
  const payload = {
    name,
    gender: $("elder-gender").value || null,
    address: $("elder-address").value.trim() || null,
    living_type: $("elder-living").value || null,
  };
  if (state.editingElderId != null) {
    payload.is_active = Number($("elder-active").value);
    await apiJson(`/api/v1/elders/${state.editingElderId}`, { method: "PATCH", body: payload });
    showToast("老人档案已更新", "success");
  } else {
    await apiJson("/api/v1/elders", { method: "POST", body: payload });
    showToast("老人档案已创建", "success");
  }
  resetElderForm();
  await loadManageData();
}

function resetContactForm() {
  $("contact-form").reset();
  $("contact-priority").value = "1";
  $("contact-channel").value = "IN_APP";
  $("contact-active").value = "1";
  $("contact-submit").textContent = "新增联系人";
  $("contact-cancel").classList.add("hidden");
  state.editingContactId = null;
}

function startEditContact(contactId) {
  const contact = state.contacts.find((item) => item.id === contactId);
  if (!contact) return;
  state.editingContactId = contact.id;
  $("contact-name").value = contact.name;
  $("contact-phone").value = contact.phone;
  $("contact-relation").value = contact.relation || "";
  $("contact-priority").value = String(contact.priority);
  $("contact-channel").value = contact.notify_channel;
  $("contact-active").value = String(contact.is_active);
  $("contact-submit").textContent = "保存修改";
  $("contact-cancel").classList.remove("hidden");
}

async function handleContactSubmit(event) {
  event.preventDefault();
  const elderId = Number($("contact-elder").value);
  if (!elderId) throw new Error("请选择所属老人");
  const name = $("contact-name").value.trim();
  const phone = $("contact-phone").value.trim();
  if (!name) throw new Error("请填写联系人姓名");
  if (phone.length < 5) throw new Error("联系人电话至少需要 5 个字符");
  const priority = Number($("contact-priority").value);
  if (!Number.isInteger(priority) || priority < 1 || priority > 99) {
    throw new Error("优先级必须是 1～99 的整数");
  }
  const payload = {
    name,
    phone,
    relation: $("contact-relation").value.trim() || null,
    priority,
    notify_channel: $("contact-channel").value,
    is_active: Number($("contact-active").value),
  };
  if (state.editingContactId != null) {
    await apiJson(`/api/v1/contacts/${state.editingContactId}`, { method: "PATCH", body: payload });
    showToast("联系人已更新", "success");
  } else {
    await apiJson(`/api/v1/elders/${elderId}/contacts`, { method: "POST", body: payload });
    showToast("联系人已新增", "success");
  }
  resetContactForm();
  await loadContacts();
}

async function refreshAll() {
  if (state.refreshPromise) {
    state.refreshQueued = true;
    return state.refreshPromise;
  }
  state.refreshPromise = (async () => {
    try {
      do {
        state.refreshQueued = false;
        await refreshAllOnce();
      } while (state.refreshQueued);
    } finally {
      state.refreshPromise = null;
    }
  })();
  return state.refreshPromise;
}

async function refreshAllOnce() {
  let versionInfo = null;
  try {
    versionInfo = await apiJson("/api/v1/updates/version");
  } catch (_) {
    /* 版本号读取失败时仍刷新页面数据 */
  }
  const [summary, events] = await Promise.all([
    apiJson("/api/v1/dashboard/summary"),
    apiJson("/api/v1/events?limit=200"),
  ]);
  const previousIds = new Set(state.events.map((event) => event.id));
  const newEvents = events.filter((event) => !previousIds.has(event.id));
  state.events = events;
  if (versionInfo) state.updateVersion = versionInfo.version;
  renderDashboard(summary);
  renderEventList();
  if (state.eventsLoaded) {
    const detectedEvent = newEvents.find((event) => event.rule_version !== "ui-demo");
    if (detectedEvent) {
      showToast(`检测到新的疑似跌倒事件 #${detectedEvent.id}，请立即查看`, "error");
    }
  }
  state.eventsLoaded = true;
  if (state.selectedEventId != null && events.some((item) => item.id === state.selectedEventId)) {
    await loadDetail(state.selectedEventId);
  } else if (state.selectedEventId != null) {
    state.selectedEventId = null;
    state.currentDetail = null;
    renderEmptyDetail();
  }
}

async function pollEventChanges() {
  if (!state.token || !state.user) return;
  if (state.refreshPromise || state.versionCheckPromise) return;
  state.versionCheckPromise = apiJson("/api/v1/updates/version");
  let version;
  try {
    version = (await state.versionCheckPromise).version;
  } catch (_) {
    return;
  } finally {
    state.versionCheckPromise = null;
  }
  if (state.updateVersion === null || version !== state.updateVersion) {
    await refreshAll();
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
  const confirming = state.voiceConfirmingEventId === detail.id;
  const voiceBusy = state.voiceConfirmingEventId != null;
  const liveButton =
    detail.status === "AWAITING_RESPONSE" && admin
      ? `<button class="action-btn primary" data-action="voice-confirm" ${voiceBusy ? "disabled" : ""}>${confirming ? "正在语音询问…" : "开始语音确认"}</button>`
      : "";
  const manualButtons = actions
    .map(
      ([value, label, kind]) =>
        `<button class="action-btn ${kind}" data-action="voice" data-value="${value}" ${voiceBusy ? "disabled" : ""}>${label}</button>`,
    )
    .join("");
  const buttons =
    liveButton || manualButtons
      ? `<div class="detail-actions">${liveButton}${manualButtons}</div>`
      : detail.status === "AWAITING_RESPONSE"
        ? `<p class="muted" style="margin-top:10px">等待设备端语音确认；管理员可使用真实语音或页面按钮进行确认。截止时间后仍无应答，后台会自动告警。</p>`
        : "";
  const voiceHint =
    detail.status === "AWAITING_RESPONSE" && admin
      ? `<p class="muted voice-hint">事件创建后，电脑会自动播报语音询问并聆听；请对着麦克风回答“救命”或“我没事”。如果没听清，可以点击“开始语音确认”重试，也可以使用下方按钮。</p>`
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
    ${confirming ? `<div class="voice-live-status">系统正在播报语音提示并聆听，请听到提示后回答“救命”或“我没事”…</div>` : ""}
    ${voiceHint}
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
    if (action === "voice-confirm") {
      const eventId = state.selectedEventId;
      if (eventId == null || state.voiceConfirmingEventId != null) return;
      state.voiceConfirmingEventId = eventId;
      if (state.currentDetail && state.currentDetail.id === eventId) {
        renderDetail(state.currentDetail);
      }
      let result;
      try {
        result = await apiJson(`/api/v1/events/${eventId}/voice-confirm`, {
          method: "POST",
        });
      } finally {
        state.voiceConfirmingEventId = null;
        if (
          state.selectedEventId === eventId &&
          state.currentDetail &&
          state.currentDetail.id === eventId
        ) {
          renderDetail(state.currentDetail);
        }
      }
      if (result.understood) {
        showToast(result.message || "语音确认完成", "success");
      } else {
        const message = result.message || "没有听清，请重试";
        const transcriptText =
          result.transcript && !message.includes(result.transcript)
            ? ` 识别文本：${result.transcript}`
            : "";
        showToast(`${message}${transcriptText}`, "error");
      }
    } else if (action === "voice") {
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
  $("tab-events").addEventListener("click", () => {
    showView("events").catch((error) => showToast(error.message, "error"));
  });
  $("tab-manage").addEventListener("click", () => {
    showView("manage").catch((error) => showToast(error.message, "error"));
  });
  $("manage-refresh-btn").addEventListener("click", () => {
    loadManageData().catch((error) => showToast(error.message, "error"));
  });
  $("manage-tab-devices").addEventListener("click", () => showManageSection("devices"));
  $("manage-tab-people").addEventListener("click", () => showManageSection("people"));
  $("camera-form").addEventListener("submit", (event) => {
    handleCameraSubmit(event).catch((error) => showToast(error.message || "摄像头保存失败", "error"));
  });
  $("camera-cancel").addEventListener("click", resetCameraForm);
  $("camera-list").addEventListener("click", async (event) => {
    const editButton = event.target.closest("[data-action='edit-camera']");
    if (editButton) {
      startEditCamera(Number(editButton.dataset.cameraId));
      return;
    }
    const detectionButton = event.target.closest(
      "[data-action='start-camera-detection'], [data-action='stop-camera-detection']",
    );
    if (!detectionButton || state.cameraActionId != null) return;
    const cameraId = Number(detectionButton.dataset.cameraId);
    const starting = detectionButton.dataset.action === "start-camera-detection";
    state.cameraActionId = cameraId;
    renderCameraList();
    try {
      await apiJson(`/api/v1/cameras/${cameraId}/detection/${starting ? "start" : "stop"}`, {
        method: "POST",
      });
      if (starting) state.previewCameraId = cameraId;
      showToast(starting ? "已发送启动命令，正在连接摄像头" : "摄像头检测已停止", "success");
    } catch (error) {
      showToast(error.message || (starting ? "启动检测失败" : "停止检测失败"), "error");
    } finally {
      state.cameraActionId = null;
      await refreshCameraList().catch(() => {});
    }
  });
  $("camera-preview-select").addEventListener("change", () => {
    state.previewCameraId = Number($("camera-preview-select").value) || null;
    cancelPreviewRequest();
    previewRuntime.cameraId = null;
    previewRuntime.hasFrame = false;
    previewRuntime.interrupted = false;
    resetPreviewSurface("正在等待实时画面…", "等待检测画面");
    refreshLivePreview().catch(() => {});
  });
  $("guardian-elder").addEventListener("change", () => {
    loadGuardians().catch((error) => showToast(error.message, "error"));
  });
  $("guardian-form").addEventListener("submit", (event) => {
    handleGuardianSubmit(event).catch((error) => showToast(error.message || "监护关系保存失败", "error"));
  });
  $("guardian-list").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-action='remove-guardian']");
    if (!button) return;
    const elderId = Number($("guardian-elder").value);
    const userId = Number(button.dataset.userId);
    if (!elderId || !userId) return;
    if (!window.confirm("确认移除该家属的监护关系？移除后其将无法访问这位老人的数据。")) return;
    try {
      await api(`/api/v1/elders/${elderId}/guardians/${userId}`, { method: "DELETE" });
      showToast("已移除监护关系", "success");
      await loadGuardians();
    } catch (error) {
      showToast(error.message || "移除失败", "error");
    }
  });
  $("user-form").addEventListener("submit", (event) => {
    handleUserSubmit(event).catch((error) => showToast(error.message || "账号保存失败", "error"));
  });
  $("user-cancel").addEventListener("click", resetUserForm);
  $("user-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-action='edit-user']");
    if (button) startEditUser(Number(button.dataset.userId));
  });
  $("elder-form").addEventListener("submit", (event) => {
    handleElderSubmit(event).catch((error) => showToast(error.message || "老人档案保存失败", "error"));
  });
  $("elder-cancel").addEventListener("click", resetElderForm);
  $("elder-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-action='edit-elder']");
    if (button) startEditElder(Number(button.dataset.elderId));
  });
  $("contact-elder").addEventListener("change", () => {
    resetContactForm();
    loadContacts().catch((error) => showToast(error.message, "error"));
  });
  $("contact-form").addEventListener("submit", (event) => {
    handleContactSubmit(event).catch((error) => showToast(error.message || "联系人保存失败", "error"));
  });
  $("contact-cancel").addEventListener("click", resetContactForm);
  $("contact-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-action='edit-contact']");
    if (button) startEditContact(Number(button.dataset.contactId));
  });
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
