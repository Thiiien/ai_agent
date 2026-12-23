const TOKEN_STORAGE_KEY = "ai_agent_owner_token";

const state = {
  token: sessionStorage.getItem(TOKEN_STORAGE_KEY) || "",
  activeTab: "chat",
  users: [],
  actAsUser: "owner",
  chatSessionId: "",
  chatBusy: false,
  dbTable: "users",
  dbOffset: 0,
  dbLimit: 50,
  dbQuery: "",
};

const $ = (id) => document.getElementById(id);

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  const idx = Math.min(Math.floor(Math.log(n) / Math.log(1024)), units.length - 1);
  return `${(n / 1024 ** idx).toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
}

function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString("vi-VN");
}

let toastTimer = null;
function showToast(msg) {
  const bar = $("toast-bar");
  bar.textContent = msg;
  bar.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => bar.classList.add("hidden"), 4000);
}

function showSecretModal(title, secretValue, { qrSvg = "", qrPayload = null } = {}) {
  $("token-modal-title").textContent = title;
  $("token-modal-value").textContent = secretValue;
  const qrSection = $("token-qr-section");
  const qrBox = $("token-qr-box");
  const qrMeta = $("token-qr-meta");
  if (qrSection && qrBox && qrSvg && qrSvg.trim().startsWith("<svg")) {
    qrBox.innerHTML = qrSvg;
    if (qrMeta && qrPayload) {
      qrMeta.textContent = `User: ${qrPayload.user_id || ""} · Assistant Core: ${qrPayload.base_url || ""}`;
    }
    qrSection.classList.remove("hidden");
  } else if (qrSection) {
    if (qrBox) qrBox.innerHTML = "";
    if (qrMeta) qrMeta.textContent = "";
    qrSection.classList.add("hidden");
  }
  $("token-modal").classList.remove("hidden");
}

async function apiFetch(path, { method = "GET", body, actAsUser = null, isForm = false } = {}) {
  const headers = {};
  if (state.token) {
    headers["Authorization"] = `Bearer ${state.token}`;
  }
  if (actAsUser && actAsUser !== "owner") {
    headers["X-Act-As-User"] = actAsUser;
  }
  let payload = body;
  if (body !== undefined && !isForm) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  const resp = await fetch(path, { method, headers, body: payload });
  if (resp.status === 401 && !path.includes("/owner/auth/")) {
    logoutOwner("Phiên đăng nhập đã hết hạn hoặc khóa Owner đã thay đổi.");
    throw new Error("Unauthorized");
  }
  const text = await resp.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!resp.ok) {
    const detail = data?.detail || `HTTP ${resp.status}`;
    const err = new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    err.status = resp.status;
    throw err;
  }
  return data;
}

/* ---------------- AUTH & BOOTSTRAP ---------------- */

async function checkAuthGate() {
  const status = await apiFetch("/api/v1/owner/auth/status");
  if (state.token) {
    try {
      await apiFetch("/api/v1/owner/auth/login", {
        method: "POST",
        body: { token: state.token },
      });
      await enterConsole();
      return;
    } catch {
      sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      state.token = "";
    }
  }

  $("console-shell").classList.add("hidden");
  $("auth-gate").classList.remove("hidden");
  $("auth-error").classList.add("hidden");

  if (!status.configured) {
    $("auth-title").textContent = "Thiết lập Khóa Owner Lần đầu";
    $("auth-subtitle").innerHTML =
      "Chưa có khóa <strong>Owner</strong> trong hệ thống. Khởi tạo ngay từ máy cục bộ để bảo vệ API và mở Owner Console.";
    $("setup-form").classList.remove("hidden");
    $("login-form").classList.add("hidden");
  } else {
    $("auth-title").textContent = "Đăng nhập Owner Console";
    $("auth-subtitle").innerHTML =
      "Nhập khóa truy cập của <strong>Owner</strong> để điều hành toàn bộ hệ thống <code>ai_agent</code>.";
    $("setup-form").classList.add("hidden");
    $("login-form").classList.remove("hidden");
  }
}

function logoutOwner(reason = "") {
  stopVoiceLivePolling();
  state.token = "";
  sessionStorage.removeItem(TOKEN_STORAGE_KEY);
  checkAuthGate().then(() => {
    if (reason) {
      const err = $("auth-error");
      err.textContent = reason;
      err.classList.remove("hidden");
    }
  });
}

async function enterConsole() {
  $("auth-gate").classList.add("hidden");
  $("console-shell").classList.remove("hidden");
  const hashTab = String(window.location.hash || "").replace(/^#/, "").trim();
  if (hashTab && document.getElementById(`tab-${hashTab}`)) {
    state.activeTab = hashTab;
  }
  await refreshGlobalHeaderAndUsers();
  await switchTab(state.activeTab);
}

/* ---------------- GLOBAL HEADER & USER SELECTORS ---------------- */

function renderToolCallingStatus(toolCallingSupported, modelName) {
  const unsupported = toolCallingSupported === false;
  const topPill = $("top-tool-status");
  if (topPill) {
    topPill.classList.toggle("hidden", !unsupported);
    if (unsupported) {
      topPill.textContent = "Tools: Không hỗ trợ gọi công cụ (Fallback đơn bước)";
    }
  }
  const warnBox = $("model-tool-warning");
  if (warnBox) {
    warnBox.classList.toggle("hidden", !unsupported);
    warnBox.innerHTML = unsupported
      ? `<strong>Cảnh báo giới hạn công cụ:</strong> Model <code>${escapeHtml(
          modelName || ""
        )}</code> vừa từ chối lược đồ gọi hàm (<code>does not support tools</code>). Assistant đang tự động chạy ở chế độ hội thoại &amp; tra cứu Knowledge Base đơn bước không đính kèm công cụ cho tới khi bạn bổ sung khuôn mẫu gọi hàm hoặc chuyển sang Model Chat khác.`
      : "";
  }
}

async function refreshGlobalHeaderAndUsers() {
  const [overview, users] = await Promise.all([
    apiFetch("/api/v1/owner/overview"),
    apiFetch("/api/v1/owner/users"),
  ]);
  state.users = users;

  const llmOk = overview.llm?.reachable && overview.llm?.chat_model_ready;
  const llmPill = $("top-llm-status");
  llmPill.className = `pill ${llmOk ? "pill-ok" : "pill-warn"}`;
  llmPill.textContent = `Chat LLM: ${overview.active_chat_model} (${
    overview.llm?.reachable ? `${overview.llm.latency_ms ?? 0} ms` : "Offline"
  })`;
  renderToolCallingStatus(overview.tool_calling_supported, overview.active_chat_model);

  const embPill = $("top-embed-status");
  if (overview.embedding_circuit_open) {
    embPill.className = "pill pill-warn";
    embPill.textContent = `Embedding: ${overview.locked_embedding_model} (Circuit Open · FTS5 0ms)`;
  } else {
    embPill.className = `pill ${overview.llm?.embedding_model_ready ? "pill-ok" : "pill-neutral"}`;
    embPill.textContent = `Embedding: ${overview.locked_embedding_model} (Locked)`;
  }

  const webPill = $("top-web-status");
  if (webPill) {
    const wp = overview.web_policy || {};
    const domCount = (wp.allowed_web_domains || []).length;
    webPill.className = `pill ${wp.enable_web_search ? "pill-warn" : "pill-neutral"}`;
    webPill.textContent = wp.enable_web_search
      ? `Web: Taint-Locked (${domCount ? `${domCount} domains` : "HTTPS Public"})`
      : "Web: Offline (Air-Gapped)";
  }

  const auditPill = $("top-audit-status");
  const auditOk = overview.audit?.valid;
  auditPill.className = `pill ${auditOk ? "pill-ok" : "pill-danger"}`;
  auditPill.textContent = `Ed25519: ${auditOk ? "VALID" : "INVALID"} (${
    overview.audit?.verified_receipts ?? 0
  } receipts)`;

  const pendingCount = overview.counts?.pending_approvals ?? 0;
  const badge = $("nav-pending-badge");
  badge.textContent = String(pendingCount);
  badge.classList.toggle("hidden", pendingCount === 0);

  populateUserDropdowns(users);
  renderOverviewKpis(overview);
  if ($("ui-knowledge-cutoff") && overview.model_knowledge_cutoff) {
    $("ui-knowledge-cutoff").textContent = overview.model_knowledge_cutoff;
  }
  $("soul-prompt-view").textContent = overview.soul_prompt || "";
}

function populateUserDropdowns(users) {
  const activeUsers = users.filter((u) => u.is_active);
  if (!activeUsers.some((u) => u.user_id === state.actAsUser)) {
    state.actAsUser = "owner";
  }

  const chatSelect = $("chat-act-as");
  chatSelect.innerHTML = activeUsers
    .map(
      (u) =>
        `<option value="${escapeHtml(u.user_id)}" ${
          u.user_id === state.actAsUser ? "selected" : ""
        }>${escapeHtml(u.user_id)}${u.is_owner ? " (Owner - Toàn quyền)" : " (User - Bị giới hạn ACL)"}</option>`
    )
    .join("");

  const ragUser = $("rag-test-user");
  const prevRag = ragUser.value || "owner";
  ragUser.innerHTML = activeUsers
    .map(
      (u) =>
        `<option value="${escapeHtml(u.user_id)}" ${
          u.user_id === prevRag ? "selected" : ""
        }>Tìm dưới quyền: ${escapeHtml(u.user_id)}</option>`
    )
    .join("");

  const sessFilter = $("sessions-user-filter");
  const prevFilter = sessFilter.value || "";
  sessFilter.innerHTML =
    `<option value="">Tất cả Users</option>` +
    users
      .map(
        (u) =>
          `<option value="${escapeHtml(u.user_id)}" ${
            u.user_id === prevFilter ? "selected" : ""
          }>${escapeHtml(u.user_id)}</option>`
      )
      .join("");

  const dataUser = $("userdata-user-select");
  const prevDataUser = dataUser.value || "owner";
  dataUser.innerHTML = users
    .map(
      (u) =>
        `<option value="${escapeHtml(u.user_id)}" ${
          u.user_id === prevDataUser ? "selected" : ""
        }>${escapeHtml(u.user_id)}</option>`
    )
    .join("");

  const bridgePolUser = $("bridge-policy-user");
  if (bridgePolUser) {
    const nonOwnerUsers = users.filter((u) => !u.is_owner && u.user_id !== "shared_room");
    const policyTargets = [
      { user_id: "shared_room", label: "shared_room (Voice Station — Không gian chung)" },
      ...nonOwnerUsers.map((u) => ({
        user_id: u.user_id,
        label: `${u.user_id} (${u.display_name || u.user_id})`,
      })),
    ];
    const prevPolUser = bridgePolUser.value || "shared_room";
    bridgePolUser.innerHTML = policyTargets
      .map(
        (t) =>
          `<option value="${escapeHtml(t.user_id)}" ${
            t.user_id === prevPolUser ? "selected" : ""
          }>${escapeHtml(t.label)}</option>`
      )
      .join("");
  }

  const vsTestUser = $("vs-test-ann-user");
  if (vsTestUser) {
    const prevTestUser = vsTestUser.value || "";
    vsTestUser.innerHTML =
      `<option value="">Mặc định theo thiết bị / Shared Room</option>` +
      activeUsers
        .map(
          (u) =>
            `<option value="${escapeHtml(u.user_id)}" ${
              u.user_id === prevTestUser ? "selected" : ""
            }>${escapeHtml(u.user_id)} (${escapeHtml(u.display_name || u.user_id)})</option>`
        )
        .join("");
  }

  const schedNewUser = $("sched-new-user");
  if (schedNewUser) {
    const prevSchedUser = schedNewUser.value || "owner";
    schedNewUser.innerHTML = activeUsers
      .map(
        (u) =>
          `<option value="${escapeHtml(u.user_id)}" ${
            u.user_id === prevSchedUser ? "selected" : ""
          }>${escapeHtml(u.user_id)} (${escapeHtml(u.display_name || u.user_id)})</option>`
      )
      .join("");
  }

  updateImpersonationBanner();
}

function updateImpersonationBanner() {
  const banner = $("impersonation-banner");
  if (state.actAsUser === "owner") {
    banner.classList.add("hidden");
  } else {
    banner.classList.remove("hidden");
    banner.innerHTML = `Đang giả lập <strong>User: ${escapeHtml(
      state.actAsUser
    )}</strong> qua header <code>X-Act-As-User</code> — Assistant chỉ thấy tài liệu/Sandbox của <strong>${escapeHtml(
      state.actAsUser
    )}</strong> và mọi biên nhận <code>Receipt</code> đều gắn nhãn <code>"impersonated_by": "owner"</code>.`;
  }
}

/* ---------------- NAVIGATION ---------------- */

async function switchTab(tabName) {
  state.activeTab = tabName;
  syncVoiceLivePolling();
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("hidden", panel.id !== `tab-${tabName}`);
  });

  if (tabName === "chat") await loadChatSessionsForActiveUser();
  if (tabName === "models") await loadModelsTab();
  if (tabName === "users") await loadUsersTab();
  if (tabName === "bridges") await loadBridgesTab();
  if (tabName === "voice") await loadVoiceTab();
  if (tabName === "scheduler") await loadSchedulerTab();
  if (tabName === "connectors") await loadConnectorsTab();
  if (tabName === "desktop") await loadDesktopTab();
  if (tabName === "experience") await loadExperienceTab();
  if (tabName === "sessions") await loadSessionsTab();
  if (tabName === "knowledge") await loadKnowledgeTab();
  if (tabName === "governance") await loadGovernanceTab();
  if (tabName === "database") await loadDatabaseTab();
}

/* ---------------- 1. TEST CHAT PLAYGROUND ---------------- */

async function loadChatSessionsForActiveUser() {
  updateImpersonationBanner();
  const sessions = await apiFetch("/api/v1/sessions", { actAsUser: state.actAsUser });
  const sel = $("chat-session-select");
  sel.innerHTML =
    `<option value="">-- Phiên mới (tự sinh session_id) --</option>` +
    sessions
      .map(
        (s) =>
          `<option value="${escapeHtml(s.session_id)}" ${
            s.session_id === state.chatSessionId ? "selected" : ""
          }>${escapeHtml(s.title || s.session_id)} (${s.turn_count} lượt)</option>`
      )
      .join("");

  if (state.chatSessionId && sessions.some((s) => s.session_id === state.chatSessionId)) {
    await renderExistingChatSession(state.chatSessionId);
  } else {
    state.chatSessionId = "";
    $("chat-messages").innerHTML =
      `<div class="empty-state">Phiên kiểm thử mới dưới tư cách <strong>${escapeHtml(
        state.actAsUser
      )}</strong>. Hãy gửi tin nhắn đầu tiên!</div>`;
  }
}

async function renderExistingChatSession(sessionId) {
  const detail = await apiFetch(`/api/v1/sessions/${encodeURIComponent(sessionId)}`, {
    actAsUser: state.actAsUser,
  });
  const box = $("chat-messages");
  if (!detail.messages || detail.messages.length === 0) {
    box.innerHTML = `<div class="empty-state">Session trống.</div>`;
    return;
  }
  box.innerHTML = "";
  for (const m of detail.messages) {
    appendChatBubble(m.role === "user" ? "user" : "assistant", m.text);
  }
  box.scrollTop = box.scrollHeight;
}

const DESKTOP_SCREENSHOT_TOKEN_RE =
  /!\[([^\]]*)\]\((\/api\/v1\/owner\/desktop\/screenshots\/dshot_[a-f0-9]{12}\.png)\)|(\/api\/v1\/owner\/desktop\/screenshots\/dshot_[a-f0-9]{12}\.png)/g;

async function loadAuthenticatedScreenshot(containerEl, url, altText) {
  const statusEl = document.createElement("div");
  statusEl.className = "small muted";
  statusEl.textContent = "Đang tải ảnh chụp màn hình...";
  containerEl.appendChild(statusEl);
  try {
    const headers = {};
    if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
    const resp = await fetch(url, { headers });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    statusEl.remove();
    const link = document.createElement("a");
    link.href = objUrl;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.title = "Nhấn để mở ảnh toàn màn hình";
    const img = document.createElement("img");
    img.className = "chat-screenshot-img";
    img.src = objUrl;
    img.alt = altText || "Ảnh chụp màn hình Desktop Node";
    link.appendChild(img);
    containerEl.appendChild(link);
    const box = $("chat-messages");
    if (box) box.scrollTop = box.scrollHeight;
  } catch {
    statusEl.textContent = "Không thể tải ảnh chụp màn hình (cần quyền Owner trực tiếp hoặc ảnh đã hết hạn).";
  }
}

function renderChatMessageText(contentEl, text, { allowScreenshots = true } = {}) {
  const raw = String(text ?? "");
  if (contentEl?.parentElement) {
    contentEl.parentElement.dataset.rawText = raw;
    syncChatLessonActionVisibility(contentEl.parentElement);
  }
  contentEl.textContent = "";
  if (!allowScreenshots) {
    contentEl.textContent = raw;
    return;
  }
  DESKTOP_SCREENSHOT_TOKEN_RE.lastIndex = 0;
  let lastIdx = 0;
  let matched = false;
  let m;
  while ((m = DESKTOP_SCREENSHOT_TOKEN_RE.exec(raw)) !== null) {
    matched = true;
    if (m.index > lastIdx) {
      contentEl.appendChild(document.createTextNode(raw.slice(lastIdx, m.index)));
    }
    const altText = m[1] || "Ảnh chụp màn hình";
    const shotUrl = m[2] || m[3];
    const wrap = document.createElement("div");
    wrap.className = "chat-screenshot-wrap";
    contentEl.appendChild(wrap);
    loadAuthenticatedScreenshot(wrap, shotUrl, altText);
    lastIdx = m.index + m[0].length;
  }
  if (!matched) {
    contentEl.textContent = raw;
    return;
  }
  if (lastIdx < raw.length) {
    contentEl.appendChild(document.createTextNode(raw.slice(lastIdx)));
  }
}

function syncChatLessonActionVisibility(bubble) {
  if (!bubble || !bubble.classList.contains("msg-assistant")) return;
  const actions = bubble.querySelector(".msg-actions");
  if (!actions) return;
  const raw = String(bubble.dataset.rawText || "").trim();
  const show = Boolean(state.token) && Boolean(raw) && raw !== "..." && !raw.startsWith("[Lỗi]:");
  actions.classList.toggle("hidden", !show);
}

function appendChatBubble(role, text) {
  const box = $("chat-messages");
  const empty = box.querySelector(".empty-state");
  if (empty) empty.remove();

  const div = document.createElement("div");
  div.className = `msg ${role === "user" ? "msg-user" : "msg-assistant"}`;
  div.dataset.rawText = String(text ?? "");
  const contentEl = document.createElement("div");
  contentEl.className = "msg-text";
  div.appendChild(contentEl);
  if (role !== "user" && state.token) {
    const actionsEl = document.createElement("div");
    actionsEl.className = "msg-actions hidden";
    const captureBtn = document.createElement("button");
    captureBtn.type = "button";
    captureBtn.className = "btn btn-ghost btn-xs act-chat-capture-lesson";
    captureBtn.textContent = "Ghi bài học";
    actionsEl.appendChild(captureBtn);
    div.appendChild(actionsEl);
  }
  renderChatMessageText(contentEl, text, { allowScreenshots: role !== "user" });
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
  return { bubble: div, contentEl };
}

function attachTurnMeta(bubble, { mode, tools = [], citations = [], metrics = null, stageNote = "" }) {
  let meta = bubble.querySelector(".msg-meta");
  if (!meta) {
    meta = document.createElement("div");
    meta.className = "msg-meta";
    bubble.appendChild(meta);
  }
  const chips = [];
  if (stageNote) chips.push(`<span class="badge badge-warn">${escapeHtml(stageNote)}</span>`);
  if (mode) chips.push(`<span class="badge badge-neutral">mode: ${escapeHtml(mode)}</span>`);
  if (metrics) {
    chips.push(
      `<span class="badge badge-ok">${escapeHtml(metrics.model)} · ${escapeHtml(
        metrics.latency_ms
      )} ms</span>`
    );
  }
  for (const t of tools) {
    const tierCls =
      t.risk_tier === "high" ? "badge-danger" : t.risk_tier === "medium" ? "badge-warn" : "badge-neutral";
    const seq = t.receipt_seq !== null && t.receipt_seq !== undefined ? ` #${t.receipt_seq}` : "";
    chips.push(`<span class="badge ${tierCls}">tool: ${escapeHtml(t.tool_name)}${escapeHtml(seq)}</span>`);
  }
  for (const c of citations) {
    chips.push(`<span class="badge badge-ok">cite: ${escapeHtml(c.chunk_id || c.source)}</span>`);
  }
  meta.innerHTML = chips.join("");
}

function attachInlineApprovalCard(bubble, appr) {
  const card = document.createElement("div");
  card.className = "approval-card";
  card.innerHTML = `
    <div><strong>Yêu cầu Phê duyệt HITL (${escapeHtml(appr.risk_tier.toUpperCase())})</strong> — <code>${escapeHtml(
      appr.approval_id
    )}</code></div>
    <div class="small">Công cụ: <code>${escapeHtml(appr.tool_name)}</code> | Tham số: <code>${escapeHtml(
      JSON.stringify(appr.arguments)
    )}</code></div>
    <div class="row wrap gap-sm">
      <input type="text" class="appr-reason grow" placeholder="Lý do phê duyệt / từ chối (tùy chọn)..." />
      <button type="button" class="btn btn-success btn-sm appr-approve-btn">Chấp thuận (Approve)</button>
      <button type="button" class="btn btn-danger btn-sm appr-reject-btn">Từ chối (Reject)</button>
    </div>
  `;

  const handleDecision = async (decision) => {
    const reason = card.querySelector(".appr-reason").value;
    card.querySelectorAll("button").forEach((b) => (b.disabled = true));
    try {
      const res = await apiFetch(`/api/v1/approvals/${encodeURIComponent(appr.approval_id)}/decide`, {
        method: "POST",
        body: { decision, reason },
      });
      state.chatSessionId = res.session_id;
      card.innerHTML = `<div class="small">Đã xử lý <strong>${escapeHtml(
        res.status.toUpperCase()
      )}</strong> (Receipt #${escapeHtml(res.approval_receipt_seq)}${
        res.execution_receipt_seq !== null ? ` → Exec #${escapeHtml(res.execution_receipt_seq)}` : ""
      }).</div>`;
      const { bubble: nextBubble } = appendChatBubble("assistant", res.reply);
      if (res.pending_approval) {
        renderApprovalCard(nextBubble, res.pending_approval);
      }
      await refreshGlobalHeaderAndUsers();
      await loadChatSessionsForActiveUser();
    } catch (err) {
      showToast(`Lỗi duyệt yêu cầu: ${err.message}`);
      card.querySelectorAll("button").forEach((b) => (b.disabled = false));
    }
  };

  card.querySelector(".appr-approve-btn").addEventListener("click", () => handleDecision("approve"));
  card.querySelector(".appr-reject-btn").addEventListener("click", () => handleDecision("reject"));
  bubble.appendChild(card);
}

async function sendChatMessage(message) {
  if (state.chatBusy) return;
  state.chatBusy = true;
  $("chat-send-btn").disabled = true;

  appendChatBubble("user", `[${state.actAsUser}] ${message}`);
  const { bubble, contentEl } = appendChatBubble("assistant", "...");

  const mode = $("chat-mode-select").value;
  const useStream = $("chat-stream-toggle").checked;
  const body = {
    message,
    session_id: state.chatSessionId || null,
    mode,
  };

  try {
    if (!useStream) {
      const res = await apiFetch("/api/v1/chat", {
        method: "POST",
        body,
        actAsUser: state.actAsUser,
      });
      state.chatSessionId = res.session_id;
      renderChatMessageText(contentEl, res.reply, { allowScreenshots: true });
      attachTurnMeta(bubble, {
        mode: res.execution_mode,
        tools: res.tool_calls,
        citations: res.citations,
        metrics: res.metrics,
      });
      if (res.status === "pending_approval" && res.approval_request) {
        attachInlineApprovalCard(bubble, res.approval_request);
      }
    } else {
      await streamChatTurn(body, bubble, contentEl);
    }
    await refreshGlobalHeaderAndUsers();
    const sessions = await apiFetch("/api/v1/sessions", { actAsUser: state.actAsUser });
    const sel = $("chat-session-select");
    sel.innerHTML =
      `<option value="">-- Phiên mới (tự sinh session_id) --</option>` +
      sessions
        .map(
          (s) =>
            `<option value="${escapeHtml(s.session_id)}" ${
              s.session_id === state.chatSessionId ? "selected" : ""
            }>${escapeHtml(s.title || s.session_id)} (${s.turn_count} lượt)</option>`
        )
        .join("");
  } catch (err) {
    contentEl.textContent = `[Lỗi]: ${err.message}`;
  } finally {
    state.chatBusy = false;
    $("chat-send-btn").disabled = false;
  }
}

async function streamChatTurn(body, bubble, contentEl) {
  const headers = { "Content-Type": "application/json" };
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  if (state.actAsUser && state.actAsUser !== "owner") {
    headers["X-Act-As-User"] = state.actAsUser;
  }

  const resp = await fetch("/api/v1/chat/stream", {
    method: "POST",
    headers,
    body: JSON.stringify(body),
  });
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(errText || `HTTP ${resp.status}`);
  }

  contentEl.textContent = "Đang xử lý yêu cầu...";
  let hasRealToken = false;
  let streamedText = "";
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  const liveTools = [];

  const handleEvent = (eventName, payload) => {
    if (eventName === "token") {
      if (!hasRealToken) {
        contentEl.textContent = "";
        hasRealToken = true;
      }
      const chunk = payload.text || "";
      streamedText += chunk;
      contentEl.textContent = streamedText;
      $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
    } else if (eventName === "stage") {
      attachTurnMeta(bubble, { stageNote: `stage: ${payload.stage}`, tools: liveTools });
    } else if (eventName === "tool_call" && payload.phase === "start") {
      if (!hasRealToken) {
        const label =
          payload.tool_name === "web_search" || payload.tool_name === "fetch_webpage"
            ? `Đang tra cứu Web Source (${payload.tool_name})...`
            : `Đang chạy ${payload.tool_name}...`;
        contentEl.textContent = label;
      }
      attachTurnMeta(bubble, { stageNote: `running: ${payload.tool_name}`, tools: liveTools });
    } else if (eventName === "tool_call" && payload.phase === "end") {
      liveTools.push({
        tool_name: payload.tool_name,
        risk_tier: payload.risk_tier || "low",
        receipt_seq: payload.receipt_seq,
      });
      if (!hasRealToken) {
        contentEl.textContent = "Đang tổng hợp câu trả lời...";
      }
      attachTurnMeta(bubble, { tools: liveTools });
    } else if (eventName === "approval_required") {
      if (payload.session_id) state.chatSessionId = payload.session_id;
      if (!hasRealToken) {
        contentEl.textContent = `Hành động '${payload.tool_name}' tạm dừng chờ phê duyệt.`;
      }
      attachInlineApprovalCard(bubble, payload);
    } else if (eventName === "done") {
      state.chatSessionId = payload.session_id;
      if (hasRealToken) {
        renderChatMessageText(contentEl, streamedText, { allowScreenshots: true });
      }
      attachTurnMeta(bubble, {
        mode: payload.execution_mode,
        tools: payload.tool_calls || liveTools,
        citations: payload.citations || [],
        metrics: payload.metrics || null,
      });
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let sepIdx;
    while ((sepIdx = buffer.indexOf("\n\n")) !== -1) {
      const rawBlock = buffer.slice(0, sepIdx).trim();
      buffer = buffer.slice(sepIdx + 2);
      if (!rawBlock) continue;
      let evName = "message";
      const dataLines = [];
      for (const line of rawBlock.split("\n")) {
        if (line.startsWith("event:")) evName = line.slice(6).trim();
        else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
      }
      if (dataLines.length) {
        try {
          handleEvent(evName, JSON.parse(dataLines.join("\n")));
        } catch {
          /* ignore malformed chunk */
        }
      }
    }
  }
}

/* ---------------- 2. SYSTEM & MODELS ---------------- */

function renderOverviewKpis(overview) {
  const c = overview.counts || {};
  const vecCol = overview.vector_collection || "knowledge_base";
  const sqlChunks = overview.sqlite_chunks ?? c.knowledge_chunks ?? 0;
  const vecCount = overview.chroma_vectors ?? c.chroma_vectors ?? 0;
  const syncNote = overview.embedding_circuit_open
    ? "Ngắt mạch tạm · FTS5"
    : overview.vector_sync_in_progress
      ? "Đang đồng bộ…"
      : vecCount === sqlChunks
        ? "Đã đồng bộ"
        : "Chờ đồng bộ";
  const items = [
    ["Users", c.users ?? 0],
    ["Sessions", c.sessions ?? 0],
    ["Memories", c.memories ?? 0],
    ["Tasks", c.tasks ?? 0],
    ["Knowledge Docs", c.knowledge_documents ?? 0],
    [`Vectors (${vecCol})`, `${vecCount} / ${sqlChunks} (${syncNote})`],
    ["Pending Approvals", c.pending_approvals ?? 0],
    ["SQLite Size", formatBytes(c.db_size_bytes)],
  ];
  $("overview-kpis").innerHTML = items
    .map(
      ([label, val]) => `
      <div class="kpi-card">
        <div class="kpi-label">${escapeHtml(label)}</div>
        <div class="kpi-val">${escapeHtml(val)}</div>
      </div>`
    )
    .join("");
}

async function loadModelsTab() {
  const info = await apiFetch("/api/v1/owner/models");
  const embedBase = (info.locked_embedding_model || "bge-m3").split(":")[0].toLowerCase();
  const chatCandidates = (info.installed_models || []).filter(
    (m) => !m.name.toLowerCase().startsWith(embedBase)
  );

  const sel = $("model-switcher-select");
  if (chatCandidates.length === 0) {
    sel.innerHTML = `<option value="${escapeHtml(info.active_chat_model)}">${escapeHtml(
      info.active_chat_model
    )}</option>`;
  } else {
    const names = chatCandidates.map((m) => m.name);
    if (!names.includes(info.active_chat_model) && !names.includes(`${info.active_chat_model}:latest`)) {
      chatCandidates.unshift({ name: info.active_chat_model, size_bytes: 0, quantization_level: "" });
    }
    sel.innerHTML = chatCandidates
      .map((m) => {
        const isCurrent =
          m.name === info.active_chat_model || m.name === `${info.active_chat_model}:latest`;
        const extra = m.size_bytes ? ` (${formatBytes(m.size_bytes)})` : "";
        return `<option value="${escapeHtml(m.name)}" ${isCurrent ? "selected" : ""}>${escapeHtml(
          m.name + extra
        )}</option>`;
      })
      .join("");
  }

  if ($("model-cutoff-input")) {
    $("model-cutoff-input").value = info.model_knowledge_cutoff || "10/2023";
  }
  renderToolCallingStatus(info.tool_calling_supported, info.active_chat_model);

  const details = info.active_model_details || {};
  const cutoffLine = `Knowledge Cutoff: ${info.model_knowledge_cutoff || "10/2023"}`;
  const toolLine = `Tool Calling: ${
    info.tool_calling_supported === false ? "Unsupported (Fallback đơn bước)" : "Supported"
  }`;
  $("active-model-params").textContent =
    details.parameters || details.modelfile
      ? `Active Chat Model: ${info.active_chat_model}\n${cutoffLine}\n${toolLine}\nParameters:\n${
          details.parameters || "(mặc định)"
        }`
      : `Active Chat Model: ${info.active_chat_model}\n${cutoffLine}\n${toolLine}\nLocked Embedding Model: ${info.locked_embedding_model}`;

  const running = info.running_models || [];
  $("running-models-box").innerHTML = running.length
    ? `<table class="data-table"><thead><tr><th>Model</th><th>RAM</th><th>Hết hạn Keep-Alive</th></tr></thead><tbody>${running
        .map(
          (m) =>
            `<tr><td><code>${escapeHtml(m.name)}</code></td><td>${escapeHtml(
              formatBytes(m.size_bytes)
            )}</td><td>${escapeHtml(formatTime(m.expires_at))}</td></tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="small muted">Hiện không có model nào giữ trong RAM (Ollama sẽ tự nạp ở lượt gọi kế tiếp).</div>`;

  const installed = info.installed_models || [];
  $("installed-models-box").innerHTML = installed.length
    ? `<table class="data-table"><thead><tr><th>Tên Model</th><th>Dung lượng</th><th>Tham số / Quant</th></tr></thead><tbody>${installed
        .map(
          (m) =>
            `<tr><td><code>${escapeHtml(m.name)}</code></td><td>${escapeHtml(
              formatBytes(m.size_bytes)
            )}</td><td>${escapeHtml(
              [m.parameter_size, m.quantization_level].filter(Boolean).join(" · ") || "—"
            )}</td></tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="small muted">Không lấy được danh sách model (kiểm tra Ollama đang chạy chưa).</div>`;

  const wp = info.web_policy || {};
  if ($("ui-knowledge-cutoff") && info.model_knowledge_cutoff) {
    $("ui-knowledge-cutoff").textContent = info.model_knowledge_cutoff;
  }
  if ($("web-policy-enabled")) {
    $("web-policy-enabled").checked = Boolean(wp.enable_web_search);
    $("web-policy-domains").value = (wp.allowed_web_domains || []).join(", ");
    const srcLabel = wp.source === "database" ? `SQLite (${formatTime(wp.updated_at)})` : ".env mặc định";
    const modeLabel = wp.enable_web_search ? "ĐANG MỞ (Taint Lock + Anti-SSRF kích hoạt)" : "ĐANG TẮT (100% Air-Gapped)";
    let engineLabel = " · Search Engine: HTTPS Web";
    if (wp.searxng_base_url) {
      engineLabel = ` · SearXNG: ${wp.searxng_base_url}`;
    } else if (info.web_search_html_url) {
      try {
        engineLabel = ` · Search Engine: ${new URL(info.web_search_html_url).hostname}`;
      } catch {
        engineLabel = ` · Search Engine: ${info.web_search_html_url}`;
      }
    }
    $("web-policy-meta").textContent = `Trạng thái: ${modeLabel} · Nguồn cấu hình: ${srcLabel}${engineLabel}`;
  }
}

/* ---------------- 3. USERS & ACCESS KEYS ---------------- */

async function loadUsersTab() {
  const users = await apiFetch("/api/v1/owner/users");
  state.users = users;
  populateUserDropdowns(users);

  $("users-tbody").innerHTML = users
    .map((u) => {
      const roleBadge = u.is_owner
        ? `<span class="badge badge-warn">Owner</span>`
        : `<span class="badge badge-neutral">User</span>`;
      const statusBadge = u.is_active
        ? `<span class="badge badge-ok">Active</span>`
        : `<span class="badge badge-danger">Disabled</span>`;

      const actions = [];
      actions.push(
        `<button type="button" class="btn btn-secondary btn-sm act-chat-user" data-uid="${escapeHtml(
          u.user_id
        )}">Chat thử</button>`
      );
      actions.push(
        `<button type="button" class="btn btn-ghost btn-sm act-rotate-user" data-uid="${escapeHtml(
          u.user_id
        )}">Xoay Token</button>`
      );
      if (!u.is_owner) {
        actions.push(
          `<button type="button" class="btn btn-ghost btn-sm act-toggle-user" data-uid="${escapeHtml(
            u.user_id
          )}" data-active="${u.is_active ? "1" : "0"}">${u.is_active ? "Khóa" : "Mở khóa"}</button>`
        );
        actions.push(
          `<button type="button" class="btn btn-danger btn-sm act-del-user" data-uid="${escapeHtml(
            u.user_id
          )}">Xóa</button>`
        );
      }

      return `<tr>
        <td><code>${escapeHtml(u.user_id)}</code></td>
        <td>${escapeHtml(u.display_name)}</td>
        <td>${roleBadge}</td>
        <td>${statusBadge}</td>
        <td><span class="small muted">${escapeHtml(u.auth_source)}</span></td>
        <td>${u.session_count}</td>
        <td>${u.memory_count}</td>
        <td>${u.task_count}</td>
        <td>${u.document_count}</td>
        <td>${u.sandbox_file_count}</td>
        <td><div class="row wrap gap-sm">${actions.join("")}</div></td>
      </tr>`;
    })
    .join("");
}

/* ---------------- 4. SESSIONS EXPLORER ---------------- */

async function loadSessionsTab() {
  const filterUid = $("sessions-user-filter").value;
  const qs = filterUid ? `?user_id=${encodeURIComponent(filterUid)}` : "";
  const sessions = await apiFetch(`/api/v1/owner/sessions${qs}`);
  const tbody = $("sessions-tbody");

  if (!sessions.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">Chưa có Session nào.</td></tr>`;
    return;
  }

  tbody.innerHTML = sessions
    .map(
      (s) => `<tr>
        <td><code>${escapeHtml(s.user_id)}</code></td>
        <td>
          <div><strong>${escapeHtml(s.title || "(Không tiêu đề)")}</strong></div>
          <div class="small muted"><code>${escapeHtml(s.session_id)}</code></div>
        </td>
        <td>${s.turn_count}</td>
        <td class="small">${escapeHtml(formatTime(s.updated_at))}</td>
        <td>
          <div class="row gap-sm">
            <button type="button" class="btn btn-secondary btn-sm act-view-sess" data-sid="${escapeHtml(
              s.session_id
            )}">Xem</button>
            <button type="button" class="btn btn-danger btn-sm act-del-sess" data-sid="${escapeHtml(
              s.session_id
            )}">Xóa</button>
          </div>
        </td>
      </tr>`
    )
    .join("");
}

async function inspectSessionDetail(sessionId) {
  const d = await apiFetch(`/api/v1/owner/sessions/${encodeURIComponent(sessionId)}`);
  const pane = $("session-detail-pane");
  const msgsHtml = (d.messages || [])
    .map(
      (m) =>
        `<div class="list-item"><div><span class="badge ${
          m.role === "user" ? "badge-warn" : "badge-ok"
        }">${escapeHtml(m.role)}</span> <div style="margin-top:4px;white-space:pre-wrap">${escapeHtml(
          m.text
        )}</div></div></div>`
    )
    .join("");

  pane.innerHTML = `
    <div class="row between wrap">
      <div>
        <h3>${escapeHtml(d.title || d.session_id)}</h3>
        <div class="small muted">User: <code>${escapeHtml(d.user_id)}</code> · Session: <code>${escapeHtml(
          d.session_id
        )}</code> · ${d.turn_count} lượt</div>
      </div>
      <button type="button" class="btn btn-primary btn-sm" id="open-in-chat-btn">Mở tiếp trong Test Chat</button>
    </div>
    ${
      d.summary
        ? `<div class="alert alert-neutral"><strong>Rolling Summary:</strong><br/>${escapeHtml(
            d.summary
          )}</div>`
        : ""
    }
    <div class="list-clean" style="max-height:460px">${
      msgsHtml || `<div class="muted">Không có tin nhắn văn bản.</div>`
    }</div>
  `;

  $("open-in-chat-btn").addEventListener("click", async () => {
    state.actAsUser = d.user_id;
    state.chatSessionId = d.session_id;
    $("chat-act-as").value = d.user_id;
    await switchTab("chat");
  });
}

/* ---------------- 5. KNOWLEDGE & USER DATA ---------------- */

async function loadKnowledgeTab() {
  const docs = await apiFetch("/api/v1/owner/knowledge/documents");
  const tbody = $("docs-tbody");

  if (!docs.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted">Kho tri thức chưa có tài liệu nào.</td></tr>`;
  } else {
    tbody.innerHTML = docs
      .map((d) => {
        const typeBadge = d.is_sandbox_note
          ? `<span class="badge badge-neutral">Sandbox Note</span>`
          : `<span class="badge badge-ok">Knowledge Doc</span>`;

        const policyControl = d.is_sandbox_note
          ? `<span class="badge badge-neutral">private (Cố định theo Sandbox)</span>`
          : `<div class="row wrap gap-sm">
              <select class="doc-vis-sel" data-doc="${escapeHtml(d.doc_id)}">
                <option value="private" ${d.visibility === "private" ? "selected" : ""}>private</option>
                <option value="restricted" ${d.visibility === "restricted" ? "selected" : ""}>restricted</option>
                <option value="public" ${d.visibility === "public" ? "selected" : ""}>public</option>
              </select>
              <input type="text" class="doc-allowed-inp" data-doc="${escapeHtml(
                d.doc_id
              )}" value="${escapeHtml((d.allowed_users || []).join(","))}" placeholder="allowed_users" style="width:140px" />
              <button type="button" class="btn btn-secondary btn-sm act-save-policy" data-doc="${escapeHtml(
                d.doc_id
              )}">Lưu quyền</button>
            </div>`;

        return `<tr>
          <td><strong>${escapeHtml(d.display_source)}</strong><div class="small muted"><code>${escapeHtml(
            d.doc_id
          )}</code></div></td>
          <td><code>${escapeHtml(d.owner_id)}</code></td>
          <td>${typeBadge}</td>
          <td>${policyControl}</td>
          <td>${d.chunk_count}</td>
          <td class="small">${escapeHtml(formatTime(d.ingested_at))}</td>
          <td><button type="button" class="btn btn-danger btn-sm act-del-doc" data-doc="${escapeHtml(
            d.doc_id
          )}">Xóa</button></td>
        </tr>`;
      })
      .join("");
  }

  await loadSelectedUserData();
}

async function loadSelectedUserData() {
  const uid = $("userdata-user-select").value || "owner";
  const data = await apiFetch(`/api/v1/owner/users/${encodeURIComponent(uid)}/data`);

  const memItems = (data.memories || [])
    .map(
      (m) => `<li class="list-item">
        <div><span class="badge badge-neutral">${escapeHtml(m.category)}</span> ${escapeHtml(m.fact)}</div>
        <button type="button" class="btn btn-danger btn-sm act-del-mem" data-uid="${escapeHtml(
          uid
        )}" data-mid="${m.id}">×</button>
      </li>`
    )
    .join("");

  const taskItems = (data.tasks || [])
    .map(
      (t) => `<li class="list-item">
        <div><span class="badge ${t.status === "completed" ? "badge-ok" : "badge-warn"}">${escapeHtml(
          t.status
        )}</span> ${escapeHtml(t.title)} ${
          t.due_date ? `<span class="small muted">(${escapeHtml(t.due_date)})</span>` : ""
        }</div>
        <button type="button" class="btn btn-danger btn-sm act-del-task" data-uid="${escapeHtml(
          uid
        )}" data-tid="${t.id}">×</button>
      </li>`
    )
    .join("");

  const fileItems = (data.sandbox_files || [])
    .map(
      (f) => `<li class="list-item">
        <div><code>${escapeHtml(f.path)}</code> <span class="small muted">(${formatBytes(
          f.size_bytes
        )})</span></div>
        <button type="button" class="btn btn-secondary btn-sm act-read-sfile" data-uid="${escapeHtml(
          uid
        )}" data-path="${escapeHtml(f.path)}">Đọc</button>
      </li>`
    )
    .join("");

  $("userdata-content").innerHTML = `
    <div class="stack">
      <strong>Profile &amp; Memories (${(data.memories || []).length})</strong>
      <div class="small muted">Profile: ${escapeHtml(data.profile || "(Chưa thiết lập)")}</div>
      <ul class="list-clean">${memItems || `<li class="muted small">Chưa có Memory nào.</li>`}</ul>
    </div>
    <div class="stack">
      <strong>Passive Tasks (${(data.tasks || []).length})</strong>
      <ul class="list-clean">${taskItems || `<li class="muted small">Chưa có Task nào.</li>`}</ul>
    </div>
    <div class="stack">
      <strong>Sandbox Files (${(data.sandbox_files || []).length})</strong>
      <ul class="list-clean">${fileItems || `<li class="muted small">Thư mục Sandbox trống.</li>`}</ul>
    </div>
  `;
}

/* ---------------- 6. APPROVALS & AUDIT RECEIPTS ---------------- */

async function loadGovernanceTab() {
  const statusFilter = $("approvals-status-filter").value;
  const [approvals, auditData] = await Promise.all([
    apiFetch(`/api/v1/owner/approvals?status=${encodeURIComponent(statusFilter)}`),
    apiFetch("/api/v1/owner/receipts?limit=80"),
  ]);

  const v = auditData.verification || {};
  const banner = $("audit-verify-banner");
  banner.className = `alert ${v.valid ? "alert-ok" : "alert-danger"}`;
  banner.innerHTML = v.valid
    ? `Chuỗi biên nhận mật mã <strong>Ed25519 + RFC 8785 JCS HỢP LỆ 100%</strong> — Đã xác thực toàn vẹn <strong>${v.verified_receipts}</strong> biên nhận liên kết nối tiếp.`
    : `CẢNH BÁO GIẢ MẠO / LỖI CHUỖI: ${escapeHtml(v.error)}`;

  const apprTbody = $("approvals-tbody");
  apprTbody.innerHTML = approvals.length
    ? approvals
        .map((a) => {
          const stCls =
            a.status === "approved"
              ? "badge-ok"
              : a.status === "pending"
                ? "badge-warn"
                : "badge-neutral";
          const controls =
            a.status === "pending"
              ? `<div class="row gap-sm">
                  <button type="button" class="btn btn-success btn-sm act-decide-appr" data-aid="${escapeHtml(
                    a.approval_id
                  )}" data-dec="approve">Approve</button>
                  <button type="button" class="btn btn-danger btn-sm act-decide-appr" data-aid="${escapeHtml(
                    a.approval_id
                  )}" data-dec="reject">Reject</button>
                </div>`
              : `<span class="small muted">${escapeHtml(a.decision_reason || "—")}</span>`;
          return `<tr>
            <td><code>${escapeHtml(a.approval_id)}</code></td>
            <td><code>${escapeHtml(a.user_id)}</code></td>
            <td class="small"><code>${escapeHtml(a.session_id)}</code></td>
            <td><code>${escapeHtml(a.tool_name)}</code><div class="small muted">${escapeHtml(
              JSON.stringify(a.arguments)
            )}</div></td>
            <td><span class="badge ${stCls}">${escapeHtml(a.status)}</span></td>
            <td class="small">${escapeHtml(formatTime(a.expires_at))}</td>
            <td>${controls}</td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="7" class="muted">Không có Approval Request nào khớp bộ lọc.</td></tr>`;

  const recTbody = $("receipts-tbody");
  const receipts = auditData.receipts || [];
  recTbody.innerHTML = receipts.length
    ? receipts
        .map((r) => {
          const outCls =
            r.outcome === "executed" || r.outcome === "approved"
              ? "badge-ok"
              : r.outcome === "denied" || r.outcome === "rejected"
                ? "badge-danger"
                : "badge-warn";
          const imp = r.impersonated_by
            ? ` <span class="badge badge-warn">by ${escapeHtml(r.impersonated_by)}</span>`
            : "";
          const devBadge = r.device_id
            ? `<div class="small muted">device: <code>${escapeHtml(r.device_id)}</code></div>`
            : "";
          return `<tr>
            <td><strong>#${r.sequence}</strong></td>
            <td class="small">${escapeHtml(formatTime(r.timestamp))}</td>
            <td class="small"><code>${escapeHtml(r.type)}</code></td>
            <td><code>${escapeHtml(r.user_id)}</code>${imp}${devBadge}</td>
            <td><code>${escapeHtml(r.tool_name)}</code></td>
            <td><span class="badge badge-neutral">${escapeHtml(r.risk_tier)}</span></td>
            <td><span class="badge ${outCls}">${escapeHtml(r.outcome)}</span></td>
            <td class="small muted"><code>${escapeHtml((r.args_hash || "").slice(0, 18))}…</code></td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="8" class="muted">Chưa có biên nhận nào được ghi.</td></tr>`;
}

/* ---------------- 7. DATABASE INSPECTOR ---------------- */

async function loadDatabaseTab() {
  const meta = await apiFetch("/api/v1/owner/db/tables");
  $("db-summary-cards").innerHTML =
    `<div class="kpi-card"><div class="kpi-label">SQLite File</div><div class="kpi-val">${escapeHtml(
      formatBytes(meta.db_size_bytes)
    )}</div></div>` +
    `<div class="kpi-card"><div class="kpi-label">ChromaDB Vectors</div><div class="kpi-val">${escapeHtml(
      meta.chroma_vectors
    )}</div></div>` +
    (meta.tables || [])
      .map(
        (t) =>
          `<div class="kpi-card"><div class="kpi-label">${escapeHtml(
            t.table
          )}</div><div class="kpi-val">${escapeHtml(t.row_count)}</div></div>`
      )
      .join("");

  const sel = $("db-table-select");
  if (!meta.tables.some((t) => t.table === state.dbTable)) {
    state.dbTable = meta.tables[0]?.table || "users";
  }
  sel.innerHTML = meta.tables
    .map(
      (t) =>
        `<option value="${escapeHtml(t.table)}" ${
          t.table === state.dbTable ? "selected" : ""
        }>${escapeHtml(t.table)} (${t.row_count})</option>`
    )
    .join("");

  await browseCurrentDbTable();
}

async function browseCurrentDbTable() {
  const qs = new URLSearchParams({
    limit: String(state.dbLimit),
    offset: String(state.dbOffset),
    q: state.dbQuery,
  });
  const res = await apiFetch(
    `/api/v1/owner/db/tables/${encodeURIComponent(state.dbTable)}?${qs.toString()}`
  );
  const start = res.total === 0 ? 0 : res.offset + 1;
  const end = Math.min(res.offset + res.rows.length, res.total);
  $("db-page-info").textContent = `${start} - ${end} / ${res.total}`;
  $("db-prev-btn").disabled = res.offset <= 0;
  $("db-next-btn").disabled = res.offset + res.limit >= res.total;

  if (!res.rows.length) {
    $("db-rows-container").innerHTML = `<div class="empty-state">Bảng không có bản ghi nào khớp điều kiện.</div>`;
    return;
  }

  const head = res.columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("");
  const body = res.rows
    .map(
      (row) =>
        `<tr>${res.columns
          .map((c) => `<td>${escapeHtml(row[c] ?? "")}</td>`)
          .join("")}</tr>`
    )
    .join("");
  $("db-rows-container").innerHTML = `<table class="data-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

/* ---------------- EVENT LISTENERS ---------------- */

function bindEvents() {
  $("toggle-login-vis").addEventListener("click", () => {
    const inp = $("login-token-input");
    const isPw = inp.type === "password";
    inp.type = isPw ? "text" : "password";
    $("toggle-login-vis").textContent = isPw ? "Ẩn" : "Hiện";
  });

  $("setup-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("auth-error").classList.add("hidden");
    try {
      const raw = $("setup-token-input").value.trim() || null;
      const res = await apiFetch("/api/v1/owner/auth/setup", {
        method: "POST",
        body: { token: raw },
      });
      state.token = res.token;
      sessionStorage.setItem(TOKEN_STORAGE_KEY, res.token);
      $("setup-token-input").value = "";
      showSecretModal("Khóa Truy cập Owner Của Bạn (Chỉ hiện 1 lần)", res.token, {
        qrSvg: res.pairing_qr_svg,
        qrPayload: res.pairing_qr_payload,
      });
      await enterConsole();
    } catch (err) {
      $("auth-error").textContent = err.message;
      $("auth-error").classList.remove("hidden");
    }
  });

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("auth-error").classList.add("hidden");
    try {
      const tok = $("login-token-input").value.trim();
      await apiFetch("/api/v1/owner/auth/login", { method: "POST", body: { token: tok } });
      state.token = tok;
      sessionStorage.setItem(TOKEN_STORAGE_KEY, tok);
      $("login-token-input").value = "";
      await enterConsole();
    } catch (err) {
      $("auth-error").textContent = err.message;
      $("auth-error").classList.remove("hidden");
    }
  });

  $("token-copy-btn").addEventListener("click", async () => {
    const val = $("token-modal-value").textContent;
    await navigator.clipboard.writeText(val);
    showToast("Đã sao chép khóa vào Clipboard.");
  });
  $("token-modal-close").addEventListener("click", () => $("token-modal").classList.add("hidden"));

  $("logout-btn").addEventListener("click", () => logoutOwner());
  $("global-refresh-btn").addEventListener("click", async () => {
    await refreshGlobalHeaderAndUsers();
    await switchTab(state.activeTab);
    showToast("Đã làm mới dữ liệu toàn hệ thống.");
  });

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  // Chat events
  $("chat-act-as").addEventListener("change", async (e) => {
    state.actAsUser = e.target.value;
    state.chatSessionId = "";
    await loadChatSessionsForActiveUser();
  });

  $("chat-session-select").addEventListener("change", async (e) => {
    state.chatSessionId = e.target.value;
    if (state.chatSessionId) await renderExistingChatSession(state.chatSessionId);
    else await loadChatSessionsForActiveUser();
  });

  $("chat-new-session-btn").addEventListener("click", async () => {
    state.chatSessionId = "";
    $("chat-session-select").value = "";
    await loadChatSessionsForActiveUser();
  });

  $("chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("chat-form").requestSubmit();
    }
  });

  $("chat-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = $("chat-input");
    const msg = inp.value.trim();
    if (!msg) return;
    inp.value = "";
    await sendChatMessage(msg);
  });

  // Models events
  $("switch-model-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const modelId = $("model-switcher-select").value;
    const cutoffEl = $("model-cutoff-input");
    const cutoff = cutoffEl ? cutoffEl.value.trim() : "";
    const payload = cutoff ? { model_id: modelId, knowledge_cutoff: cutoff } : { model_id: modelId };
    try {
      const res = await apiFetch("/api/v1/owner/models/select", {
        method: "POST",
        body: payload,
      });
      showToast(
        `Đã chuyển Model Chat sang '${res.active_chat_model}' (mốc kiến thức: ${res.model_knowledge_cutoff}).`
      );
      await refreshGlobalHeaderAndUsers();
      await loadModelsTab();
    } catch (err) {
      showToast(`Không thể đổi model: ${err.message}`);
    }
  });

  $("web-policy-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const enabled = $("web-policy-enabled").checked;
    const rawDomains = $("web-policy-domains").value;
    const domains = rawDomains
      .split(/[,;\s]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    try {
      const res = await apiFetch("/api/v1/owner/web-policy", {
        method: "PUT",
        body: { enable_web_search: enabled, allowed_web_domains: domains },
      });
      showToast(
        res.enable_web_search
          ? "Đã bật tra cứu Web Source (kèm Taint Lock & Anti-SSRF)."
          : "Đã tắt tra cứu Web Source (chế độ Air-Gapped)."
      );
      await refreshGlobalHeaderAndUsers();
      await loadModelsTab();
    } catch (err) {
      showToast(`Lỗi lưu chính sách Web: ${err.message}`);
    }
  });

  // Users events
  $("create-user-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const userId = $("new-user-id").value.trim();
      const displayName = $("new-user-name").value.trim();
      const rawTok = $("new-user-token").value.trim() || null;
      const res = await apiFetch("/api/v1/owner/users", {
        method: "POST",
        body: { user_id: userId, display_name: displayName, token: rawTok },
      });
      $("create-user-form").reset();
      showSecretModal(`Bearer Token của User '${res.user.user_id}' (Chỉ hiện 1 lần)`, res.token, {
        qrSvg: res.pairing_qr_svg,
        qrPayload: res.pairing_qr_payload,
      });
      await loadUsersTab();
      await refreshGlobalHeaderAndUsers();
    } catch (err) {
      showToast(`Lỗi tạo User: ${err.message}`);
    }
  });

  $("users-tbody").addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const uid = btn.dataset.uid;
    try {
      if (btn.classList.contains("act-chat-user")) {
        state.actAsUser = uid;
        state.chatSessionId = "";
        await switchTab("chat");
      } else if (btn.classList.contains("act-rotate-user")) {
        if (!confirm(`Cấp lại Bearer Token mới cho '${uid}'? Token cũ trong SQLite sẽ hết hiệu lực.`))
          return;
        const res = await apiFetch(`/api/v1/owner/users/${encodeURIComponent(uid)}/rotate-token`, {
          method: "POST",
          body: {},
        });
        if (uid === "owner") {
          state.token = res.token;
          sessionStorage.setItem(TOKEN_STORAGE_KEY, res.token);
        }
        showSecretModal(`Token mới của '${uid}' (Chỉ hiện 1 lần)`, res.token, {
          qrSvg: res.pairing_qr_svg,
          qrPayload: res.pairing_qr_payload,
        });
        await loadUsersTab();
      } else if (btn.classList.contains("act-toggle-user")) {
        const currentlyActive = btn.dataset.active === "1";
        await apiFetch(`/api/v1/owner/users/${encodeURIComponent(uid)}`, {
          method: "PATCH",
          body: { is_active: !currentlyActive },
        });
        showToast(`Đã ${currentlyActive ? "khóa" : "mở khóa"} User '${uid}'.`);
        await loadUsersTab();
      } else if (btn.classList.contains("act-del-user")) {
        if (
          !confirm(
            `XÓA HẲN User '${uid}' cùng toàn bộ Sessions, Memories, Tasks, tài liệu riêng và thư mục Sandbox? (Biên nhận kiểm toán Receipt vẫn được giữ nguyên).`
          )
        )
          return;
        await apiFetch(`/api/v1/owner/users/${encodeURIComponent(uid)}`, { method: "DELETE" });
        showToast(`Đã xóa User '${uid}' và dọn sạch dữ liệu liên quan.`);
        await loadUsersTab();
        await refreshGlobalHeaderAndUsers();
      }
    } catch (err) {
      showToast(`Lỗi thao tác User: ${err.message}`);
    }
  });

  // Sessions events
  $("sessions-user-filter").addEventListener("change", () => loadSessionsTab());
  $("sessions-tbody").addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const sid = btn.dataset.sid;
    try {
      if (btn.classList.contains("act-view-sess")) {
        await inspectSessionDetail(sid);
      } else if (btn.classList.contains("act-del-sess")) {
        if (!confirm(`Xóa vĩnh viễn Session '${sid}'?`)) return;
        await apiFetch(`/api/v1/owner/sessions/${encodeURIComponent(sid)}`, { method: "DELETE" });
        if (state.chatSessionId === sid) state.chatSessionId = "";
        $("session-detail-pane").innerHTML = `<div class="empty-state">Đã xóa Session.</div>`;
        await loadSessionsTab();
        await refreshGlobalHeaderAndUsers();
      }
    } catch (err) {
      showToast(`Lỗi Session: ${err.message}`);
    }
  });

  // Knowledge & User Data events
  $("upload-doc-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = $("upload-file-input").files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    fd.append("visibility", $("upload-visibility").value);
    fd.append("allowed_users", $("upload-allowed-users").value);
    try {
      const res = await apiFetch("/api/v1/knowledge/upload", {
        method: "POST",
        body: fd,
        isForm: true,
      });
      $("upload-doc-form").reset();
      showToast(`Đã nạp thành công (${res.total_chunks} chunks).`);
      await loadKnowledgeTab();
      await refreshGlobalHeaderAndUsers();
    } catch (err) {
      showToast(`Lỗi upload tài liệu: ${err.message}`);
    }
  });

  $("test-rag-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const targetUser = $("rag-test-user").value;
    const query = $("rag-test-query").value.trim();
    if (!query) return;
    try {
      const res = await apiFetch("/api/v1/knowledge/search", {
        method: "POST",
        body: { query, top_k: 4 },
        actAsUser: targetUser,
      });
      const hits = res.hits || [];
      $("rag-test-results").innerHTML = hits.length
        ? hits
            .map(
              (h) =>
                `<div class="list-item"><div><strong>[${escapeHtml(
                  h.citation_id
                )}]</strong> (score ${h.score.toFixed(3)})<div class="small">${escapeHtml(
                  h.content.slice(0, 220)
                )}…</div></div></div>`
            )
            .join("")
        : `<div class="alert alert-warn">0 đoạn trích hợp lệ cho User <strong>${escapeHtml(
            targetUser
          )}</strong> (đã bị chặn bởi Pre-LLM Access Policy hoặc không khớp nội dung).</div>`;
    } catch (err) {
      showToast(`Lỗi tra cứu thử: ${err.message}`);
    }
  });

  const reindexBtn = $("reindex-kb-btn");
  if (reindexBtn) {
    reindexBtn.addEventListener("click", async () => {
      reindexBtn.disabled = true;
      const origLabel = reindexBtn.textContent;
      reindexBtn.textContent = "Đang Re-index...";
      try {
        const res = await apiFetch("/api/v1/owner/knowledge/reindex", { method: "POST" });
        showToast(
          `Đã Re-index ${res.reindexed_count} tài liệu (${res.total_chunks} chunks · Parent-Child ${res.child_max_chars}/${res.parent_max_chars} chars).`
        );
        await loadKnowledgeTab();
        await refreshGlobalHeaderAndUsers();
      } catch (err) {
        showToast(`Lỗi Re-index Knowledge Base: ${err.message}`);
      } finally {
        reindexBtn.disabled = false;
        reindexBtn.textContent = origLabel;
      }
    });
  }

  $("docs-tbody").addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const docId = btn.dataset.doc;
    try {
      if (btn.classList.contains("act-save-policy")) {
        const vis = document.querySelector(`.doc-vis-sel[data-doc="${docId}"]`).value;
        const rawUsers = document.querySelector(`.doc-allowed-inp[data-doc="${docId}"]`).value;
        const allowed = rawUsers
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
        await apiFetch(`/api/v1/owner/knowledge/documents/${encodeURIComponent(docId)}`, {
          method: "PATCH",
          body: { visibility: vis, allowed_users: allowed },
        });
        showToast("Đã cập nhật đồng bộ Access Policy trên SQLite & ChromaDB.");
        await loadKnowledgeTab();
      } else if (btn.classList.contains("act-del-doc")) {
        if (!confirm(`Xóa tài liệu '${docId}' khỏi Knowledge Base?`)) return;
        await apiFetch(`/api/v1/owner/knowledge/documents/${encodeURIComponent(docId)}`, {
          method: "DELETE",
        });
        showToast("Đã xóa tài liệu khỏi Knowledge Base.");
        await loadKnowledgeTab();
        await refreshGlobalHeaderAndUsers();
      }
    } catch (err) {
      showToast(`Lỗi thao tác tài liệu: ${err.message}`);
    }
  });

  $("userdata-user-select").addEventListener("change", () => loadSelectedUserData());
  $("sandbox-preview-close").addEventListener("click", () =>
    $("sandbox-preview-box").classList.add("hidden")
  );

  $("userdata-content").addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const uid = btn.dataset.uid;
    try {
      if (btn.classList.contains("act-del-mem")) {
        await apiFetch(
          `/api/v1/owner/users/${encodeURIComponent(uid)}/memories/${encodeURIComponent(
            btn.dataset.mid
          )}`,
          { method: "DELETE" }
        );
        await loadSelectedUserData();
      } else if (btn.classList.contains("act-del-task")) {
        await apiFetch(
          `/api/v1/owner/users/${encodeURIComponent(uid)}/tasks/${encodeURIComponent(
            btn.dataset.tid
          )}`,
          { method: "DELETE" }
        );
        await loadSelectedUserData();
      } else if (btn.classList.contains("act-read-sfile")) {
        const res = await apiFetch(
          `/api/v1/owner/users/${encodeURIComponent(uid)}/sandbox-file?path=${encodeURIComponent(
            btn.dataset.path
          )}`
        );
        $("sandbox-preview-title").textContent = `Sandbox [${uid}]: ${res.path} (${formatBytes(
          res.size_bytes
        )})`;
        $("sandbox-preview-content").textContent = res.content;
        $("sandbox-preview-box").classList.remove("hidden");
      }
    } catch (err) {
      showToast(`Lỗi dữ liệu User: ${err.message}`);
    }
  });

  // Governance events
  $("approvals-status-filter").addEventListener("change", () => loadGovernanceTab());
  $("verify-chain-btn").addEventListener("click", async () => {
    await loadGovernanceTab();
    await refreshGlobalHeaderAndUsers();
    showToast("Đã kiểm chứng lại toàn bộ chuỗi chữ ký số Ed25519.");
  });

  $("approvals-tbody").addEventListener("click", async (e) => {
    const btn = e.target.closest(".act-decide-appr");
    if (!btn) return;
    const aid = btn.dataset.aid;
    const decision = btn.dataset.dec;
    try {
      await apiFetch(`/api/v1/approvals/${encodeURIComponent(aid)}/decide`, {
        method: "POST",
        body: { decision, reason: `Decided from Owner Console (${decision})` },
      });
      showToast(`Đã ${decision === "approve" ? "chấp thuận" : "từ chối"} yêu cầu ${aid}.`);
      await loadGovernanceTab();
      await refreshGlobalHeaderAndUsers();
    } catch (err) {
      showToast(`Lỗi xử lý phê duyệt: ${err.message}`);
    }
  });

  // Database Inspector events
  $("db-table-select").addEventListener("change", async (e) => {
    state.dbTable = e.target.value;
    state.dbOffset = 0;
    await browseCurrentDbTable();
  });

  $("db-search-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    state.dbQuery = $("db-search-input").value.trim();
    state.dbOffset = 0;
    await browseCurrentDbTable();
  });

  $("db-prev-btn").addEventListener("click", async () => {
    state.dbOffset = Math.max(0, state.dbOffset - state.dbLimit);
    await browseCurrentDbTable();
  });

  $("db-next-btn").addEventListener("click", async () => {
    state.dbOffset += state.dbLimit;
    await browseCurrentDbTable();
  });

  bindBridgeEvents();
  bindVoiceEvents();
  bindSchedulerEvents();
  bindConnectorEvents();
  bindDesktopEvents();
  bindExperienceEvents();
}

function splitCsvInput(raw) {
  return String(raw || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function parseRiskOverridesInput(raw) {
  const out = {};
  for (const part of splitCsvInput(raw)) {
    const eqIdx = part.indexOf("=");
    if (eqIdx <= 0) continue;
    const key = part.slice(0, eqIdx).trim();
    const tier = part.slice(eqIdx + 1).trim().toLowerCase();
    if (key && tier) out[key] = tier;
  }
  return out;
}

function formatRiskOverridesInput(obj) {
  return Object.entries(obj || {})
    .map(([k, v]) => `${k}=${v}`)
    .join(", ");
}

async function loadSelectedUserBridgePolicy() {
  const sel = $("bridge-policy-user");
  if (!sel || !sel.value) {
    if ($("bridge-policy-bridges")) $("bridge-policy-bridges").value = "";
    if ($("bridge-policy-areas")) $("bridge-policy-areas").value = "";
    if ($("bridge-policy-devices")) $("bridge-policy-devices").value = "";
    if ($("bridge-policy-overrides")) $("bridge-policy-overrides").value = "";
    return;
  }
  const pol = await apiFetch(`/api/v1/owner/bridges/access-policy/${encodeURIComponent(sel.value)}`);
  $("bridge-policy-bridges").value = (pol.bridge_ids || []).join(", ");
  $("bridge-policy-areas").value = (pol.areas || []).join(", ");
  $("bridge-policy-devices").value = (pol.device_ids || []).join(", ");
  $("bridge-policy-overrides").value = formatRiskOverridesInput(pol.risk_tier_overrides);
}

async function loadBridgesTab() {
  const [bridgesData, alertsData, companionData] = await Promise.all([
    apiFetch("/api/v1/owner/bridges"),
    apiFetch("/api/v1/owner/bridges/alerts"),
    apiFetch("/api/v1/owner/companion/devices"),
  ]);
  const bridges = bridgesData.bridges || [];
  const alerts = alertsData.alerts || [];
  const companionDevices = companionData.devices || [];

  const companionTbody = $("companion-devices-tbody");
  if (companionTbody) {
    companionTbody.innerHTML = companionDevices.length
      ? companionDevices
          .map((d) => {
            const caps = (d.capabilities || []).length
              ? d.capabilities
                  .map((c) => `<span class="badge badge-neutral">${escapeHtml(c)}</span>`)
                  .join(" ")
              : `<span class="small muted">Chưa bật quyền</span>`;
            const statusBadge = d.revoked
              ? `<span class="badge badge-danger">Đã thu hồi</span>`
              : d.online
                ? `<span class="badge badge-ok">Trực tuyến</span>`
                : `<span class="badge badge-neutral">Ngoại tuyến</span>`;
            const actionBtn = d.revoked
              ? `<span class="small muted">—</span>`
              : `<button type="button" class="btn btn-danger btn-sm act-revoke-companion" data-did="${escapeHtml(
                  d.device_id
                )}">Thu hồi thiết bị</button>`;
            return `
            <tr>
              <td><code>${escapeHtml(d.device_id)}</code></td>
              <td><code>${escapeHtml(d.user_id)}</code></td>
              <td>${escapeHtml(d.device_name)} <span class="badge badge-neutral">${escapeHtml(
                d.platform
              )}</span></td>
              <td class="row wrap gap-sm">${caps}</td>
              <td>${statusBadge}</td>
              <td class="small">${escapeHtml(formatTime(d.last_seen_at))}</td>
              <td>${actionBtn}</td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="7" class="muted">Chưa có Companion Device nào được ghép nối.</td></tr>`;
  }

  const bridgesTbody = $("bridges-tbody");
  bridgesTbody.innerHTML = bridges.length
    ? bridges
        .map(
          (b) => `
          <tr>
            <td><code>${escapeHtml(b.bridge_id)}</code></td>
            <td>${escapeHtml(b.display_name)}</td>
            <td><code>${escapeHtml(b.base_url)}</code></td>
            <td class="small">
              Token: <span class="badge ${b.has_bridge_token ? "badge-ok" : "badge-neutral"}">${
                b.has_bridge_token ? escapeHtml(b.bridge_token_masked) : "trống"
              }</span><br/>
              Webhook: <span class="badge ${b.has_webhook_secret ? "badge-ok" : "badge-neutral"}">${
                b.has_webhook_secret ? escapeHtml(b.webhook_secret_masked) : "trống"
              }</span>
            </td>
            <td><span class="badge ${
              b.last_health_status === "ok" ? "badge-ok" : "badge-warn"
            }">${escapeHtml(b.last_health_status)}</span></td>
            <td>${escapeHtml(b.device_count)}</td>
            <td class="small">${escapeHtml(formatTime(b.last_sync_at))}</td>
            <td class="row wrap gap-sm">
              <button type="button" class="btn btn-secondary btn-sm act-bridge-health" data-bid="${escapeHtml(
                b.bridge_id
              )}">Kiểm tra kết nối</button>
              <button type="button" class="btn btn-secondary btn-sm act-bridge-sync" data-bid="${escapeHtml(
                b.bridge_id
              )}">Đồng bộ thiết bị</button>
              <button type="button" class="btn btn-danger btn-sm act-bridge-del" data-bid="${escapeHtml(
                b.bridge_id
              )}">Xóa</button>
            </td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="8" class="muted">Chưa đăng ký Device Bridge nào.</td></tr>`;

  const allDevices = bridges.flatMap((b) => b.devices || []);
  $("connected-devices-tbody").innerHTML = allDevices.length
    ? allDevices
        .map(
          (d) => `
          <tr>
            <td><code>${escapeHtml(d.device_id)}</code></td>
            <td>${escapeHtml(d.name)}</td>
            <td>${escapeHtml(d.area || "—")}</td>
            <td><span class="badge badge-neutral">${escapeHtml(d.control_type)}</span></td>
            <td><code>${escapeHtml(d.state)}</code></td>
            <td>
              <select class="dev-risk-sel" data-did="${escapeHtml(d.device_id)}">
                <option value="low" ${d.risk_tier === "low" ? "selected" : ""}>low</option>
                <option value="medium" ${d.risk_tier === "medium" ? "selected" : ""}>medium</option>
                <option value="high" ${d.risk_tier === "high" ? "selected" : ""}>high</option>
              </select>
            </td>
            <td>
              <button type="button" class="btn btn-secondary btn-sm act-save-dev-risk" data-did="${escapeHtml(
                d.device_id
              )}">Cập nhật Risk Tier</button>
            </td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="7" class="muted">Chưa có Connected Device nào được đồng bộ.</td></tr>`;

  $("bridge-alerts-tbody").innerHTML = alerts.length
    ? alerts
        .map(
          (a) => `
          <tr>
            <td class="small">${escapeHtml(formatTime(a.timestamp))}</td>
            <td><code>${escapeHtml(a.device_id)}</code></td>
            <td><span class="badge ${
              a.severity === "critical"
                ? "badge-danger"
                : a.severity === "warning"
                  ? "badge-warn"
                  : "badge-neutral"
            }">${escapeHtml(a.severity)}</span></td>
            <td><strong>${escapeHtml(a.title)}</strong><div class="small muted">${escapeHtml(
              a.message
            )}</div></td>
            <td><code>${escapeHtml((a.recipient_user_ids || []).join(", "))}</code></td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="5" class="muted">Chưa có sự kiện cảnh báo Webhook nào.</td></tr>`;

  await loadSelectedUserBridgePolicy();
}

function bindBridgeEvents() {
  const regForm = $("bridge-register-form");
  if (!regForm) return;

  regForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const payload = {
        bridge_id: $("bridge-id-input").value.trim(),
        display_name: $("bridge-name-input").value.trim(),
        base_url: $("bridge-url-input").value.trim(),
        bridge_token: $("bridge-token-input").value.trim() || null,
        webhook_secret: $("bridge-webhook-secret-input").value.trim() || null,
      };
      await apiFetch("/api/v1/owner/bridges", { method: "POST", body: payload });
      $("bridge-token-input").value = "";
      $("bridge-webhook-secret-input").value = "";
      showToast(`Đã lưu Device Bridge '${payload.bridge_id}'.`);
      await loadBridgesTab();
    } catch (err) {
      showToast(`Lỗi lưu Device Bridge: ${err.message}`);
    }
  });

  $("bridge-policy-user").addEventListener("change", () => loadSelectedUserBridgePolicy());

  $("bridge-policy-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const uid = $("bridge-policy-user").value;
    if (!uid) {
      showToast("Hãy tạo ít nhất một tài khoản User trước khi lưu Access Policy.");
      return;
    }
    try {
      await apiFetch(`/api/v1/owner/bridges/access-policy/${encodeURIComponent(uid)}`, {
        method: "PUT",
        body: {
          bridge_ids: splitCsvInput($("bridge-policy-bridges").value),
          areas: splitCsvInput($("bridge-policy-areas").value),
          device_ids: splitCsvInput($("bridge-policy-devices").value),
          risk_tier_overrides: parseRiskOverridesInput($("bridge-policy-overrides").value),
        },
      });
      showToast(`Đã cập nhật Access Policy thiết bị cho User '${uid}'.`);
      await loadSelectedUserBridgePolicy();
    } catch (err) {
      showToast(`Lỗi cập nhật Access Policy: ${err.message}`);
    }
  });

  $("bridges-tbody").addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const bid = btn.dataset.bid;
    try {
      if (btn.classList.contains("act-bridge-health")) {
        const res = await apiFetch(`/api/v1/owner/bridges/${encodeURIComponent(bid)}/health`, {
          method: "POST",
        });
        showToast(
          res.reachable
            ? `Cầu nối '${bid}' kết nối thành công.`
            : `Không kết nối được cầu nối '${bid}': ${res.detail}`
        );
        await loadBridgesTab();
      } else if (btn.classList.contains("act-bridge-sync")) {
        const res = await apiFetch(`/api/v1/owner/bridges/${encodeURIComponent(bid)}/sync`, {
          method: "POST",
        });
        showToast(`Đã đồng bộ ${res.synced_count} Connected Devices từ '${bid}'.`);
        await loadBridgesTab();
      } else if (btn.classList.contains("act-bridge-del")) {
        if (!confirm(`Xóa Device Bridge '${bid}' cùng danh mục thiết bị của cầu nối này?`)) return;
        await apiFetch(`/api/v1/owner/bridges/${encodeURIComponent(bid)}`, { method: "DELETE" });
        showToast(`Đã xóa Device Bridge '${bid}'.`);
        await loadBridgesTab();
      }
    } catch (err) {
      showToast(`Lỗi thao tác cầu nối: ${err.message}`);
    }
  });

  const companionTbody = $("companion-devices-tbody");
  if (companionTbody) {
    companionTbody.addEventListener("click", async (e) => {
      const btn = e.target.closest(".act-revoke-companion");
      if (!btn) return;
      const did = btn.dataset.did;
      if (
        !confirm(
          `Thu hồi Companion Device '${did}'? Kết nối thời gian thực và mọi quyền Device Action của thiết bị này sẽ bị ngắt ngay lập tức.`
        )
      ) {
        return;
      }
      try {
        await apiFetch(`/api/v1/owner/companion/devices/${encodeURIComponent(did)}/revoke`, {
          method: "POST",
        });
        showToast(`Đã thu hồi Companion Device '${did}'.`);
        await loadBridgesTab();
      } catch (err) {
        showToast(`Lỗi thu hồi thiết bị: ${err.message}`);
      }
    });
  }

  $("connected-devices-tbody").addEventListener("click", async (e) => {
    const btn = e.target.closest(".act-save-dev-risk");
    if (!btn) return;
    const did = btn.dataset.did;
    const sel = Array.from(document.querySelectorAll(".dev-risk-sel")).find(
      (el) => el.dataset.did === did
    );
    if (!sel) return;
    try {
      await apiFetch(`/api/v1/owner/bridges/devices/${encodeURIComponent(did)}`, {
        method: "PATCH",
        body: { risk_tier: sel.value },
      });
      showToast(`Đã cập nhật Risk Tier của '${did}' lên '${sel.value}'.`);
      await loadBridgesTab();
    } catch (err) {
      showToast(`Không thể cập nhật Risk Tier: ${err.message}`);
    }
  });
}

/* ---------------- 9. HOME NODE & VOICE STATION ---------------- */

const VOICE_LIVE_POLL_MS = 1500;

const voiceUiState = {
  stations: [],
  connectedDevices: [],
  pollTimer: null,
  pollInFlight: false,
  stationSelectorSignature: null,
};

function splitTokensInput(raw) {
  return String(raw || "")
    .split(/[,\r\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function setInlineFeedback(elId, message, variant = "ok") {
  const el = $(elId);
  if (!el) return;
  if (!message) {
    el.className = "alert hidden";
    el.textContent = "";
    return;
  }
  el.className = `alert alert-${variant}`;
  el.textContent = message;
}

const LISTENING_STATE_META = {
  idle: { badge: "badge-neutral", label: "Đang trực mic" },
  listening: { badge: "badge-ok", label: "Đang chờ câu lệnh" },
  processing: { badge: "badge-ok", label: "Đang chờ Assistant phản hồi..." },
  speaking: { badge: "badge-ok", label: "Đang phát loa" },
  muted: { badge: "badge-warn", label: "Đang tắt mic" },
  degraded: { badge: "badge-warn", label: "Thiếu thiết bị âm thanh" },
  offline: { badge: "badge-danger", label: "Ngoại tuyến" },
};

function getListeningStateMeta(listeningState) {
  const key = String(listeningState || "idle").toLowerCase();
  return (
    LISTENING_STATE_META[key] || {
      badge: "badge-neutral",
      label: String(listeningState || "Đang trực mic"),
    }
  );
}

function shouldPollVoiceStations() {
  return Boolean(
    state.token && state.activeTab === "voice" && document.visibilityState !== "hidden"
  );
}

function stopVoiceLivePolling() {
  if (voiceUiState.pollTimer !== null) {
    clearInterval(voiceUiState.pollTimer);
    voiceUiState.pollTimer = null;
  }
  const badge = $("vs-live-poll-badge");
  if (badge) {
    badge.className = "badge badge-neutral";
    badge.textContent = "Tạm dừng làm mới";
  }
}

async function pollVoiceStationsOnce() {
  if (!shouldPollVoiceStations() || voiceUiState.pollInFlight) {
    return;
  }
  voiceUiState.pollInFlight = true;
  try {
    const res = await apiFetch("/api/v1/voice-station/stations");
    if (shouldPollVoiceStations()) {
      renderVoiceStations(res.stations || []);
    }
  } catch (err) {
    if (err?.status === 403) {
      stopVoiceLivePolling();
    }
    // Transient network errors during background polling are ignored silently
  } finally {
    voiceUiState.pollInFlight = false;
  }
}

function syncVoiceLivePolling() {
  if (!shouldPollVoiceStations()) {
    stopVoiceLivePolling();
    return;
  }
  if (voiceUiState.pollTimer === null) {
    voiceUiState.pollTimer = setInterval(pollVoiceStationsOnce, VOICE_LIVE_POLL_MS);
  }
  const badge = $("vs-live-poll-badge");
  if (badge) {
    badge.className = "badge badge-ok";
    badge.textContent = "Trực tiếp · 1,5s";
  }
}

function syncEdgeTtsPrivacyNote() {
  const sel = $("vs-tts-engine");
  const note = $("vs-edge-tts-privacy-note");
  if (!sel || !note) return;
  note.classList.toggle("hidden", sel.value !== "edge_tts");
}

function collectReportedAudioDevices(stations, field) {
  const seen = new Map();
  for (const st of stations || []) {
    for (const dev of st[field] || []) {
      const id = String(dev?.id || "").trim();
      const name = String(dev?.name || id).trim();
      if (!id && !name) continue;
      const key = id || name;
      if (!seen.has(key)) {
        seen.set(key, {
          id: key,
          name: name || key,
          is_default: Boolean(dev?.is_default),
          station_id: st.station_id || "",
        });
      }
    }
  }
  return Array.from(seen.values());
}

function populateAudioDeviceSelect(selectId, customInputId, devices, currentValue) {
  const sel = $(selectId);
  const customInput = $(customInputId);
  if (!sel) return;
  const saved = String(currentValue || "").trim();
  const options = [`<option value="">Mặc định hệ thống</option>`];
  let matched = saved === "";

  for (const d of devices) {
    const isSel = saved === d.id;
    if (isSel) matched = true;
    const label =
      d.name && d.name !== d.id
        ? `${d.name} (${d.id})${d.is_default ? " · mặc định" : ""}`
        : `${d.id}${d.is_default ? " · mặc định" : ""}`;
    options.push(
      `<option value="${escapeHtml(d.id)}" ${isSel ? "selected" : ""}>${escapeHtml(label)}</option>`
    );
  }

  if (saved && !matched) {
    options.push(
      `<option value="${escapeHtml(saved)}" selected>${escapeHtml(saved)} (đang lưu)</option>`
    );
    matched = true;
  }

  options.push(`<option value="__custom__">Nhập thủ công...</option>`);
  sel.innerHTML = options.join("");
  if (customInput) {
    customInput.value = "";
    customInput.classList.add("hidden");
  }
}

function readAudioDeviceValue(selectId, customInputId) {
  const sel = $(selectId);
  const customInput = $(customInputId);
  if (!sel) return "";
  if (sel.value === "__custom__") {
    return String(customInput?.value || "").trim();
  }
  return String(sel.value || "").trim();
}

function renderStationTargetSelectors(stations) {
  const list = stations || [];
  const signature = list
    .map((st) => `${st.station_id || ""}\x1f${st.room_area || ""}\x1f${st.online ? 1 : 0}`)
    .join("\x1e");
  if (signature === voiceUiState.stationSelectorSignature) {
    return;
  }
  voiceUiState.stationSelectorSignature = signature;
  for (const id of ["vs-test-mic-station", "vs-test-speak-station", "vs-test-ann-station"]) {
    const sel = $(id);
    if (!sel) continue;
    const prev = sel.value || "";
    sel.innerHTML =
      `<option value="">Tự động chọn Voice Station trực tuyến</option>` +
      list
        .map((st) => {
          const area = st.room_area ? ` · ${st.room_area}` : "";
          const onlineTag = st.online ? "trực tuyến" : "ngoại tuyến";
          return `<option value="${escapeHtml(st.station_id)}" ${
            st.station_id === prev ? "selected" : ""
          }>${escapeHtml(st.station_id)}${escapeHtml(area)} (${onlineTag})</option>`;
        })
        .join("");
  }
}

function renderVoiceStations(stations) {
  voiceUiState.stations = stations || [];
  const box = $("vs-stations-list");
  const summary = $("vs-stations-summary");
  renderStationTargetSelectors(voiceUiState.stations);
  if (!box) return;

  const onlineCount = voiceUiState.stations.filter((s) => s.online).length;
  if (summary) {
    summary.textContent = `${onlineCount} trực tuyến / ${voiceUiState.stations.length} Voice Station đã ghi nhận`;
  }

  if (!voiceUiState.stations.length) {
    box.innerHTML = `<div class="empty-state">Chưa có Voice Station nào gửi nhịp heartbeat tới Assistant Core. Khởi chạy worker Voice Station trên Home Node để theo dõi micro/loa trực tiếp; bạn vẫn có thể lưu cấu hình sẵn ở bên dưới.</div>`;
    return;
  }

  box.innerHTML = voiceUiState.stations
    .map((st) => {
      const onlineBadge = st.online
        ? `<span class="badge badge-ok">Trực tuyến</span>`
        : `<span class="badge badge-danger">Ngoại tuyến</span>`;
      const stMeta = getListeningStateMeta(st.listening_state);
      const stateBadge = `<span class="badge ${stMeta.badge}" title="${escapeHtml(
        st.listening_state || "idle"
      )}">${escapeHtml(stMeta.label)}</span>`;
      const micBadge = st.mic_available
        ? `<span class="badge badge-ok">Micro: Sẵn sàng</span>`
        : `<span class="badge badge-warn">Micro: Không có</span>`;
      const spkBadge = st.speaker_available
        ? `<span class="badge badge-ok">Loa: Sẵn sàng</span>`
        : `<span class="badge badge-warn">Loa: Không có</span>`;
      const wakeMatchBadge =
        st.last_wake_matched === true
          ? `<span class="badge badge-ok">Khớp tên đánh thức</span>`
          : st.last_wake_matched === false
            ? `<span class="badge badge-warn">Chưa khớp tên đánh thức</span>`
            : "";
      const heardTime = st.last_heard_at
        ? `<span class="small muted">${escapeHtml(formatTime(st.last_heard_at))}</span>`
        : "";
      const heardBody = st.last_heard_text
        ? `<div class="station-heard-text">${escapeHtml(st.last_heard_text)}</div>`
        : `<div class="small muted">Chưa ghi nhận câu nói nào.</div>`;
      const replyPreviewBlock = st.last_reply_preview
        ? `<div class="station-reply-preview small"><span class="muted">Phản hồi gần nhất:</span> ${escapeHtml(
            st.last_reply_preview
          )}</div>`
        : "";
      const heardBox = `
        <div class="station-heard-box">
          <div class="row between wrap gap-sm">
            <div class="row wrap gap-sm">
              <strong class="small">Vừa nghe thấy</strong>
              ${wakeMatchBadge}
            </div>
            ${heardTime}
          </div>
          ${heardBody}
          ${replyPreviewBlock}
        </div>`;
      const errBlock = st.last_error
        ? `<div class="alert alert-warn small"><strong>Lỗi gần nhất:</strong> ${escapeHtml(
            st.last_error
          )}</div>`
        : "";
      return `
        <article class="station-card">
          <div class="row between wrap gap-sm">
            <div>
              <strong><code>${escapeHtml(st.station_id)}</code></strong>
              ${st.room_area ? `<span class="small muted"> · ${escapeHtml(st.room_area)}</span>` : ""}
            </div>
            <div class="row wrap gap-sm">
              ${onlineBadge}
              ${stateBadge}
            </div>
          </div>
          <div class="row wrap gap-sm">
            ${micBadge}
            ${spkBadge}
            <span class="badge badge-neutral">Hàng đợi phát: ${escapeHtml(
              st.pending_playback_count ?? 0
            )}</span>
          </div>
          ${heardBox}
          <div class="station-meta-grid">
            <div><span class="muted">Tên đánh thức:</span> <code>${escapeHtml(
              st.active_wake_name || "—"
            )}</code></div>
            <div><span class="muted">STT:</span> <code>${escapeHtml(
              st.active_stt_engine || "—"
            )}</code></div>
            <div><span class="muted">TTS:</span> <code>${escapeHtml(
              st.active_tts_engine || "—"
            )}</code></div>
            <div><span class="muted">Nhịp gần nhất:</span> ${escapeHtml(
              formatTime(st.last_seen_at)
            )}</div>
          </div>
          ${errBlock}
        </article>`;
    })
    .join("");
}

function populateVoiceSettingsForm(vs, stations) {
  if (!vs) return;
  $("vs-enabled").checked = Boolean(vs.enabled);
  $("vs-wake-name").value = vs.wake_name || "Aegis";
  $("vs-wake-aliases").value = (vs.wake_aliases || []).join(", ");
  $("vs-language").value = vs.language || "vi";
  $("vs-stt-model").value = vs.stt_model || "sherpa-vi";
  $("vs-tts-engine").value = vs.tts_engine || "piper";
  $("vs-tts-voice").value = vs.tts_voice || "";
  $("vs-vad-threshold").value = String(vs.vad_threshold ?? 0.5);
  $("vs-barge-in-enabled").checked = Boolean(vs.barge_in_enabled);

  populateAudioDeviceSelect(
    "vs-input-device",
    "vs-input-device-custom",
    collectReportedAudioDevices(stations, "input_devices"),
    vs.input_device || ""
  );
  populateAudioDeviceSelect(
    "vs-output-device",
    "vs-output-device-custom",
    collectReportedAudioDevices(stations, "output_devices"),
    vs.output_device || ""
  );

  syncEdgeTtsPrivacyNote();

  const meta = $("vs-settings-meta");
  if (meta) {
    const src =
      vs.source === "database"
        ? `SQLite (${formatTime(vs.updated_at)})`
        : "Mặc định hệ thống";
    meta.textContent = `Nguồn cấu hình: ${src}`;
  }
}

function buildUserSelectOptionsHtml(selectedUserId) {
  const users = state.users || [];
  if (!users.length) {
    return `<option value="owner" ${selectedUserId === "owner" ? "selected" : ""}>owner</option>`;
  }
  const hasMatch = users.some((u) => u.user_id === selectedUserId);
  const opts = users.map(
    (u) =>
      `<option value="${escapeHtml(u.user_id)}" ${
        u.user_id === selectedUserId ? "selected" : ""
      }>${escapeHtml(u.user_id)} (${escapeHtml(u.display_name || u.user_id)})</option>`
  );
  if (selectedUserId && !hasMatch) {
    opts.unshift(
      `<option value="${escapeHtml(selectedUserId)}" selected>${escapeHtml(selectedUserId)}</option>`
    );
  }
  return opts.join("");
}

function createPersonMappingRow(entityId = "", userId = "owner") {
  const row = document.createElement("div");
  row.className = "row wrap gap-sm vs-person-mapping-row";
  row.innerHTML = `
    <input
      type="text"
      class="vs-pm-entity grow"
      list="vs-person-devices-datalist"
      maxlength="160"
      placeholder="vd: ha:person.alice hoặc person.alice"
      value="${escapeHtml(entityId)}"
      aria-label="Mã thực thể person.*"
    />
    <select class="vs-pm-user" aria-label="User tương ứng">
      ${buildUserSelectOptionsHtml(userId)}
    </select>
    <button type="button" class="btn btn-danger btn-sm vs-pm-remove">Xóa</button>
  `;
  return row;
}

function renderPersonMappings(mappings) {
  const container = $("vs-person-mappings-list");
  if (!container) return;
  container.innerHTML = "";
  const entries = Object.entries(mappings || {});
  if (!entries.length) {
    container.innerHTML = `<div class="small muted">Chưa có ánh xạ <code>person.*</code> nào. Nhấn "+ Thêm ánh xạ" để gắn thực thể hiện diện với một User.</div>`;
    return;
  }
  for (const [entityKey, uid] of entries) {
    container.appendChild(createPersonMappingRow(entityKey, uid));
  }
}

function renderBriefingOptInList(allowMap) {
  const box = $("vs-briefing-optin-list");
  if (!box) return;
  const users = state.users || [];
  if (!users.length) {
    box.innerHTML = `<span class="small muted">Chưa có User nào trong hệ thống.</span>`;
    return;
  }
  box.innerHTML = users
    .map((u) => {
      const checked = Boolean(allowMap && allowMap[u.user_id] === true);
      return `
        <label class="checkbox-inline">
          <input type="checkbox" class="vs-briefing-optin-cb" data-uid="${escapeHtml(
            u.user_id
          )}" ${checked ? "checked" : ""} />
          <span><code>${escapeHtml(u.user_id)}</code> (${escapeHtml(
            u.display_name || u.user_id
          )}) — ${checked ? "Đã bật opt-in" : "Đang tắt (mặc định an toàn)"}</span>
        </label>`;
    })
    .join("");
}

function populateProactiveSettingsForm(ps, devices) {
  if (!ps) return;
  voiceUiState.connectedDevices = devices || [];
  $("vs-proactive-enabled").checked = Boolean(ps.proactive_enabled);
  $("vs-quiet-start").value = ps.quiet_hours_start || "22:00";
  $("vs-quiet-end").value = ps.quiet_hours_end || "07:00";
  $("vs-cooldown-seconds").value = String(ps.announcement_cooldown_seconds ?? 300);

  const savedTriggers = ps.arrival_trigger_device_ids || [];
  const savedSet = new Set(savedTriggers.map((id) => id.toLowerCase()));
  const syncedIdsLower = new Set();

  const triggerList = $("vs-trigger-devices-list");
  if (triggerList) {
    if (voiceUiState.connectedDevices.length) {
      triggerList.innerHTML = voiceUiState.connectedDevices
        .map((d) => {
          const did = String(d.device_id || "");
          syncedIdsLower.add(did.toLowerCase());
          const checked = savedSet.has(did.toLowerCase());
          const area = d.area ? ` · ${d.area}` : "";
          return `
            <label class="checkbox-inline">
              <input type="checkbox" class="vs-trigger-device-cb" value="${escapeHtml(did)}" ${
                checked ? "checked" : ""
              } />
              <span><strong>${escapeHtml(d.name || did)}</strong> <code>${escapeHtml(
                did
              )}</code>${escapeHtml(area)} <span class="muted">(${escapeHtml(
                d.state || "—"
              )})</span></span>
            </label>`;
        })
        .join("");
    } else {
      triggerList.innerHTML = `<span class="small muted">Chưa đồng bộ Connected Device nào từ Device Bridge. Bạn có thể nhập thủ công device_id ở ô bên dưới.</span>`;
    }
  }

  const manualOnly = savedTriggers.filter((id) => !syncedIdsLower.has(id.toLowerCase()));
  $("vs-trigger-devices-manual").value = manualOnly.join(", ");

  const personDatalist = $("vs-person-devices-datalist");
  if (personDatalist) {
    const personDevices = voiceUiState.connectedDevices.filter((d) =>
      String(d.device_id || "").toLowerCase().includes("person.")
    );
    personDatalist.innerHTML = personDevices
      .map(
        (d) =>
          `<option value="${escapeHtml(d.device_id)}">${escapeHtml(d.name || d.device_id)}</option>`
      )
      .join("");
  }

  const testAnnDatalist = $("vs-test-ann-devices-datalist");
  if (testAnnDatalist) {
    const candidateSet = new Map();
    for (const id of savedTriggers) candidateSet.set(id, id);
    for (const d of voiceUiState.connectedDevices) {
      candidateSet.set(d.device_id, d.name ? `${d.name} (${d.device_id})` : d.device_id);
    }
    testAnnDatalist.innerHTML = Array.from(candidateSet.entries())
      .map(([id, label]) => `<option value="${escapeHtml(id)}">${escapeHtml(label)}</option>`)
      .join("");
  }

  renderPersonMappings(ps.person_user_mappings || {});
  renderBriefingOptInList(ps.allow_spoken_briefing_on_arrival || {});

  const meta = $("vs-proactive-meta");
  if (meta) {
    const src =
      ps.source === "database"
        ? `SQLite (${formatTime(ps.updated_at)})`
        : "Mặc định hệ thống";
    meta.textContent = `Nguồn quy tắc: ${src}`;
  }
}

async function loadVoiceTab() {
  const [stationsRes, settingsRes, proactiveRes, bridgesRes] = await Promise.all([
    apiFetch("/api/v1/voice-station/stations"),
    apiFetch("/api/v1/voice-station/settings"),
    apiFetch("/api/v1/voice-station/proactive-settings"),
    apiFetch("/api/v1/owner/bridges").catch(() => ({ bridges: [] })),
  ]);

  const stations = stationsRes.stations || [];
  const allDevices = (bridgesRes.bridges || []).flatMap((b) => b.devices || []);

  renderVoiceStations(stations);
  populateVoiceSettingsForm(settingsRes, stations);
  populateProactiveSettingsForm(proactiveRes, allDevices);
}

function bindVoiceEvents() {
  const form = $("vs-settings-form");
  if (!form) return;

  document.addEventListener("visibilitychange", () => {
    syncVoiceLivePolling();
    if (shouldPollVoiceStations()) {
      pollVoiceStationsOnce();
    }
  });

  $("vs-refresh-btn")?.addEventListener("click", async () => {
    try {
      await loadVoiceTab();
      showToast("Đã làm mới trạng thái Home Node & Voice Station.");
    } catch (err) {
      showToast(`Không thể làm mới trạng thái Voice Station: ${err.message}`);
    }
  });

  $("vs-tts-engine")?.addEventListener("change", () => syncEdgeTtsPrivacyNote());

  for (const [selId, customId] of [
    ["vs-input-device", "vs-input-device-custom"],
    ["vs-output-device", "vs-output-device-custom"],
  ]) {
    $(selId)?.addEventListener("change", (e) => {
      const customInp = $(customId);
      if (!customInp) return;
      const showCustom = e.target.value === "__custom__";
      customInp.classList.toggle("hidden", !showCustom);
      if (showCustom) customInp.focus();
    });
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    setInlineFeedback("vs-settings-feedback", "");

    const wakeName = $("vs-wake-name").value.trim();
    if (!wakeName) {
      setInlineFeedback("vs-settings-feedback", "Tên đánh thức (wake_name) không được để trống.", "danger");
      return;
    }
    const vadVal = Number($("vs-vad-threshold").value);
    if (!Number.isFinite(vadVal) || vadVal < 0.05 || vadVal > 0.95) {
      setInlineFeedback(
        "vs-settings-feedback",
        "Ngưỡng VAD phải nằm trong khoảng 0.05 đến 0.95.",
        "danger"
      );
      return;
    }

    const payload = {
      enabled: $("vs-enabled").checked,
      wake_name: wakeName,
      wake_aliases: splitTokensInput($("vs-wake-aliases").value),
      language: $("vs-language").value,
      stt_model: $("vs-stt-model").value,
      tts_engine: $("vs-tts-engine").value,
      tts_voice: $("vs-tts-voice").value.trim(),
      input_device: readAudioDeviceValue("vs-input-device", "vs-input-device-custom"),
      output_device: readAudioDeviceValue("vs-output-device", "vs-output-device-custom"),
      vad_threshold: vadVal,
      barge_in_enabled: $("vs-barge-in-enabled").checked,
    };

    try {
      const saved = await apiFetch("/api/v1/voice-station/settings", {
        method: "PUT",
        body: payload,
      });
      populateVoiceSettingsForm(saved, voiceUiState.stations);
      setInlineFeedback(
        "vs-settings-feedback",
        `Đã lưu cấu hình Voice Station (wake_name='${saved.wake_name}', tts_engine='${saved.tts_engine}', micro=${
          saved.enabled ? "bật" : "đã tắt riêng tư"
        }). Các Voice Station đang chạy sẽ tự động hot-reload ngay lập tức.`,
        "ok"
      );
      showToast("Đã lưu cấu hình Voice Station và kích hoạt hot-reload.");
    } catch (err) {
      setInlineFeedback("vs-settings-feedback", `Lỗi lưu cấu hình: ${err.message}`, "danger");
      showToast(`Lỗi lưu cấu hình Voice Station: ${err.message}`);
    }
  });

  $("vs-add-person-mapping-btn")?.addEventListener("click", () => {
    const container = $("vs-person-mappings-list");
    if (!container) return;
    if (!container.querySelector(".vs-person-mapping-row")) {
      container.innerHTML = "";
    }
    const defaultUid = state.users?.[0]?.user_id || "owner";
    container.appendChild(createPersonMappingRow("", defaultUid));
  });

  $("vs-person-mappings-list")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".vs-pm-remove");
    if (!btn) return;
    btn.closest(".vs-person-mapping-row")?.remove();
    const container = $("vs-person-mappings-list");
    if (container && !container.querySelector(".vs-person-mapping-row")) {
      renderPersonMappings({});
    }
  });

  $("vs-proactive-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    setInlineFeedback("vs-proactive-feedback", "");

    const quietStart = String($("vs-quiet-start").value || "").trim().slice(0, 5);
    const quietEnd = String($("vs-quiet-end").value || "").trim().slice(0, 5);
    const rawCooldown = String($("vs-cooldown-seconds").value || "").trim();
    const cooldown = rawCooldown === "" ? NaN : Number(rawCooldown);
    if (!Number.isInteger(cooldown) || cooldown < 0 || cooldown > 86400) {
      setInlineFeedback(
        "vs-proactive-feedback",
        "Thời gian giãn cách phải là số nguyên từ 0 đến 86400 giây.",
        "danger"
      );
      return;
    }

    const triggerIds = [];
    const seenTrigger = new Set();
    document.querySelectorAll(".vs-trigger-device-cb:checked").forEach((cb) => {
      const v = cb.value.trim();
      if (v && !seenTrigger.has(v.toLowerCase())) {
        seenTrigger.add(v.toLowerCase());
        triggerIds.push(v);
      }
    });
    for (const v of splitTokensInput($("vs-trigger-devices-manual").value)) {
      if (!seenTrigger.has(v.toLowerCase())) {
        seenTrigger.add(v.toLowerCase());
        triggerIds.push(v);
      }
    }

    const personMappings = {};
    document.querySelectorAll(".vs-person-mapping-row").forEach((row) => {
      const entityKey = row.querySelector(".vs-pm-entity")?.value.trim() || "";
      const uid = row.querySelector(".vs-pm-user")?.value.trim() || "";
      if (entityKey && uid) {
        personMappings[entityKey] = uid;
      }
    });

    const allowBriefing = {};
    document.querySelectorAll(".vs-briefing-optin-cb").forEach((cb) => {
      const uid = cb.dataset.uid;
      if (uid) allowBriefing[uid] = Boolean(cb.checked);
    });

    const payload = {
      proactive_enabled: $("vs-proactive-enabled").checked,
      quiet_hours_start: quietStart,
      quiet_hours_end: quietEnd,
      announcement_cooldown_seconds: cooldown,
      arrival_trigger_device_ids: triggerIds,
      person_user_mappings: personMappings,
      allow_spoken_briefing_on_arrival: allowBriefing,
    };

    try {
      const saved = await apiFetch("/api/v1/voice-station/proactive-settings", {
        method: "PUT",
        body: payload,
      });
      populateProactiveSettingsForm(saved, voiceUiState.connectedDevices);
      setInlineFeedback(
        "vs-proactive-feedback",
        `Đã lưu quy tắc Proactive Announcement (Quiet Hours ${saved.quiet_hours_start}–${saved.quiet_hours_end}, giãn cách ${saved.announcement_cooldown_seconds}s, ${saved.arrival_trigger_device_ids.length} thiết bị kích hoạt).`,
        "ok"
      );
      showToast("Đã lưu quy tắc Proactive Announcement.");
    } catch (err) {
      setInlineFeedback("vs-proactive-feedback", `Lỗi lưu quy tắc: ${err.message}`, "danger");
      showToast(`Lỗi lưu quy tắc Proactive Announcement: ${err.message}`);
    }
  });

  $("vs-test-mic-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const resBox = $("vs-test-mic-result");
    const btn = $("vs-test-mic-btn");
    const stationId = $("vs-test-mic-station").value.trim() || null;
    const durationSeconds = Number($("vs-test-mic-duration").value) || 4;

    btn.disabled = true;
    resBox.className = "alert alert-neutral";
    resBox.textContent = "Đang gửi lệnh tới Voice Station...";
    try {
      const startRes = await apiFetch("/api/v1/voice-station/test-mic", {
        method: "POST",
        body: { station_id: stationId, duration_seconds: durationSeconds },
      });
      let test = startRes.test || {};
      const testId = test.test_id;
      resBox.textContent = `Đã xếp lệnh thử micro (${durationSeconds} giây) cho '${test.station_id || "station"}' — chờ nghe tiếng chuông rồi nói vào micro...`;

      const deadline = Date.now() + (durationSeconds + 20) * 1000;
      while (testId && Date.now() < deadline && (test.status === "queued" || test.status === "recording")) {
        if (test.status === "recording") {
          resBox.className = "alert alert-warn";
          resBox.textContent = `Đang ghi âm ${durationSeconds} giây trên '${test.station_id}' — hãy nói tự nhiên vào micro PC ngay bây giờ...`;
        }
        await new Promise((resolve) => setTimeout(resolve, 450));
        const pollRes = await apiFetch(`/api/v1/voice-station/test-mic/${encodeURIComponent(testId)}`);
        test = pollRes.test || test;
      }

      if (test.status === "completed") {
        const peakPct = Math.round((Number(test.peak_level) || 0) * 100);
        const rmsPct = Math.round((Number(test.rms_level) || 0) * 100);
        const vadPct = Math.round((Number(test.max_vad_prob) || 0) * 100);
        const hasText = Boolean(test.transcript);
        const wakeCls = test.wake_matched ? "badge-ok" : "badge-neutral";
        const wakeText = test.wake_matched
          ? `Khớp tên đánh thức (${test.matched_phrase || test.wake_name || "OK"})`
          : `Chưa chứa tên đánh thức '${test.wake_name || "Aegis"}'`;
        resBox.className = `alert ${hasText ? "alert-ok" : "alert-warn"}`;
        resBox.innerHTML = `
          <div class="row wrap gap-sm">
            <strong>Kết quả thử Micro:</strong>
            <span class="badge ${peakPct >= 3 ? "badge-ok" : "badge-warn"}">Âm lượng đỉnh: ${peakPct}% (TB: ${rmsPct}%)</span>
            <span class="badge ${vadPct >= 45 ? "badge-ok" : "badge-warn"}">VAD tiếng nói: ${vadPct}%</span>
            <span class="badge badge-neutral">STT: ${escapeHtml(String(test.stt_latency_ms || 0))}ms</span>
            <span class="badge ${wakeCls}">${escapeHtml(wakeText)}</span>
          </div>
          <div class="small"><strong>STT nhận được:</strong> ${
            hasText
              ? `<code>${escapeHtml(test.transcript)}</code>`
              : `<span class="muted">(Không nhận ra chữ nào — kiểm tra âm lượng micro hoặc chọn lại cổng Input phía trên)</span>`
          }</div>
          <div class="small muted">Động cơ: <code>${escapeHtml(test.stt_engine || "—")}</code> · Voice Station: <code>${escapeHtml(
            test.station_id || "—"
          )}</code></div>
        `;
        showToast(hasText ? `Micro OK — STT nhận được: "${test.transcript}"` : "Đã xong thử micro nhưng chưa nhận ra lời nói.");
      } else {
        resBox.className = "alert alert-danger";
        resBox.textContent = `Thử micro chưa hoàn tất (${test.status || "timeout"}): ${
          test.error || "Voice Station không phản hồi kịp. Kiểm tra trạm đang trực tuyến."
        }`;
      }
      const stRes = await apiFetch("/api/v1/voice-station/stations");
      renderVoiceStations(stRes.stations || []);
    } catch (err) {
      resBox.className = "alert alert-danger";
      resBox.textContent = `Lỗi thử micro: ${err.message}`;
      showToast(`Lỗi thử micro: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });

  $("vs-test-speak-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const resBox = $("vs-test-speak-result");
    const btn = $("vs-test-speak-btn");
    const stationId = $("vs-test-speak-station").value.trim() || null;
    const textVal = $("vs-test-speak-text").value.trim();
    const body = { station_id: stationId };
    if (textVal) body.text = textVal;

    btn.disabled = true;
    try {
      const res = await apiFetch("/api/v1/voice-station/test-speak", {
        method: "POST",
        body,
      });
      const item = res.item || {};
      resBox.className = "alert alert-ok";
      resBox.innerHTML = `
        <div><strong>Trạng thái:</strong> <code>${escapeHtml(res.status)}</code> · <strong>Voice Station:</strong> <code>${escapeHtml(
          item.station_id || "—"
        )}</code> · <strong>Item:</strong> <code>${escapeHtml(item.item_id || "—")}</code></div>
        <div class="small"><strong>Nội dung đã xếp hàng:</strong> ${escapeHtml(item.text || "")}</div>
        <div class="small muted">Phạm vi: <code>${escapeHtml(
          item.privacy_scope || "shared_room"
        )}</code> · Hết hạn: ${escapeHtml(formatTime(item.expires_at))}</div>
      `;
      showToast(`Đã gửi yêu cầu thử giọng nói tới '${item.station_id || "station"}'.`);
      const stRes = await apiFetch("/api/v1/voice-station/stations");
      renderVoiceStations(stRes.stations || []);
    } catch (err) {
      resBox.className = "alert alert-danger";
      resBox.textContent = `Không thể thử giọng nói: ${err.message}`;
      showToast(`Lỗi thử giọng nói: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });

  $("vs-test-announcement-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const resBox = $("vs-test-announcement-result");
    const btn = $("vs-test-announcement-btn");
    const body = {
      device_id: $("vs-test-ann-device").value.trim() || null,
      person_user_id: $("vs-test-ann-user").value.trim() || null,
      station_id: $("vs-test-ann-station").value.trim() || null,
      respect_rules: $("vs-test-ann-respect-rules").checked,
    };

    btn.disabled = true;
    try {
      const res = await apiFetch("/api/v1/voice-station/test-announcement", {
        method: "POST",
        body,
      });
      const isQueued = res.status === "queued";
      const scopeCls = res.privacy_scope === "user_opted_in" ? "badge-warn" : "badge-neutral";
      const seqLabel =
        res.receipt_seq !== null && res.receipt_seq !== undefined ? `#${res.receipt_seq}` : "—";
      resBox.className = `alert ${isQueued ? "alert-ok" : "alert-warn"}`;
      resBox.innerHTML = `
        <div class="row wrap gap-sm">
          <strong>Kết quả:</strong> <code>${escapeHtml(res.status)}</code>
          <span class="badge ${isQueued ? "badge-ok" : "badge-warn"}">${escapeHtml(
            res.outcome || "—"
          )}</span>
          <span class="badge ${scopeCls}">privacy_scope: ${escapeHtml(
            res.privacy_scope || "shared_room"
          )}</span>
          <span class="badge badge-neutral">Receipt: ${escapeHtml(seqLabel)}</span>
        </div>
        <div class="small"><strong>Voice Station:</strong> <code>${escapeHtml(
          res.station_id || "—"
        )}</code>${
          res.target_user_id
            ? ` · <strong>User:</strong> <code>${escapeHtml(res.target_user_id)}</code>`
            : ""
        }${
          res.item?.item_id
            ? ` · <strong>Playback Item:</strong> <code>${escapeHtml(res.item.item_id)}</code>`
            : ""
        }</div>
        <div class="small"><strong>Câu thông báo:</strong> ${
          res.text ? escapeHtml(res.text) : `<span class="muted">(Bị chặn bởi quy tắc, không phát loa)</span>`
        }</div>
      `;
      showToast(
        isQueued
          ? `Đã xếp hàng Proactive Announcement (${res.privacy_scope}).`
          : `Proactive Announcement bị chặn theo quy tắc: ${res.outcome}.`
      );
      const stRes = await apiFetch("/api/v1/voice-station/stations");
      renderVoiceStations(stRes.stations || []);
    } catch (err) {
      resBox.className = "alert alert-danger";
      resBox.textContent = `Không thể thử thông báo vào nhà: ${err.message}`;
      showToast(`Lỗi thử thông báo vào nhà: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });
}

/* ---------------- 10. SCHEDULED ROUTINES & MORNING DIGEST ---------------- */

const schedulerUiState = {
  selectedLogsRoutineId: "",
  selectedLogsRoutineName: "",
  editingRoutineId: "",
  routinesById: new Map(),
  stations: [],
};

function _populateStationSelect(selectId, stations, emptyLabel, preferredValue = null) {
  const el = $(selectId);
  if (!el || el.tagName !== "SELECT") return;
  const currentVal = preferredValue !== null ? String(preferredValue || "") : String(el.value || "");
  const seen = new Set();
  const opts = [`<option value="">${escapeHtml(emptyLabel)}</option>`];
  for (const st of stations || []) {
    const sid = String(st?.station_id || "").trim();
    if (!sid || seen.has(sid)) continue;
    seen.add(sid);
    const onlineTag = st.online ? "Online" : "Offline";
    const roomPart = st.room_area ? ` — ${st.room_area}` : "";
    opts.push(`<option value="${escapeHtml(sid)}">${escapeHtml(`${sid}${roomPart} (${onlineTag})`)}</option>`);
  }
  if (currentVal && !seen.has(currentVal)) {
    opts.push(`<option value="${escapeHtml(currentVal)}">${escapeHtml(currentVal)}</option>`);
  }
  el.innerHTML = opts.join("");
  el.value = currentVal;
}

function resetScheduledRoutineForm() {
  schedulerUiState.editingRoutineId = "";
  const titleEl = $("sched-form-title");
  if (titleEl) titleEl.textContent = "Tạo Scheduled Routine mới";
  const btnEl = $("sched-create-btn");
  if (btnEl) btnEl.textContent = "+ Tạo Scheduled Routine";
  $("sched-edit-cancel-btn")?.classList.add("hidden");
  const userEl = $("sched-new-user");
  if (userEl) userEl.disabled = false;
  if ($("sched-new-name")) $("sched-new-name").value = "";
  if ($("sched-new-type")) $("sched-new-type").value = "cron";
  if ($("sched-new-value")) $("sched-new-value").value = "";
  if ($("sched-new-tz")) $("sched-new-tz").value = "Asia/Ho_Chi_Minh";
  if ($("sched-new-station")) $("sched-new-station").value = "";
  if ($("sched-new-prompt")) $("sched-new-prompt").value = "";
}

function startEditScheduledRoutine(routine) {
  if (!routine || !routine.id) return;
  schedulerUiState.editingRoutineId = routine.id;
  const titleEl = $("sched-form-title");
  if (titleEl) titleEl.textContent = `Chỉnh sửa Scheduled Routine (${routine.id})`;
  const btnEl = $("sched-create-btn");
  if (btnEl) btnEl.textContent = "Lưu thay đổi";
  $("sched-edit-cancel-btn")?.classList.remove("hidden");
  const userEl = $("sched-new-user");
  if (userEl) {
    if (routine.user_id) userEl.value = routine.user_id;
    userEl.disabled = true;
  }
  if ($("sched-new-name")) $("sched-new-name").value = routine.name || "";
  if ($("sched-new-type")) $("sched-new-type").value = routine.schedule_type || "cron";
  if ($("sched-new-value")) $("sched-new-value").value = routine.schedule_value || "";
  if ($("sched-new-tz")) $("sched-new-tz").value = routine.timezone || "Asia/Ho_Chi_Minh";
  if ($("sched-new-station")) {
    _populateStationSelect("sched-new-station", schedulerUiState.stations, "Không phát loa (chỉ lưu nhật ký)", routine.station_id || "");
  }
  if ($("sched-new-prompt")) $("sched-new-prompt").value = routine.prompt || "";
  $("sched-create-form")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function routineStatusBadge(status) {
  const s = String(status || "").toLowerCase();
  if (s === "active" || s === "completed") return `<span class="badge badge-ok">${escapeHtml(s)}</span>`;
  if (s === "paused" || s === "blocked_approval" || s === "suppressed_quiet_hours") {
    return `<span class="badge badge-warn">${escapeHtml(s)}</span>`;
  }
  if (s === "error") return `<span class="badge badge-danger">${escapeHtml(s)}</span>`;
  return `<span class="badge badge-neutral">${escapeHtml(s || "—")}</span>`;
}

function populateSchedulerStationsDatalist(stations) {
  schedulerUiState.stations = Array.isArray(stations) ? stations : [];
  const dl = $("sched-stations-datalist");
  if (dl) {
    const seen = new Set();
    const options = [];
    for (const st of schedulerUiState.stations) {
      const sid = String(st?.station_id || "").trim();
      if (!sid || seen.has(sid)) continue;
      seen.add(sid);
      const label = st.room_area ? `${sid} (${st.room_area})` : sid;
      options.push(`<option value="${escapeHtml(sid)}" label="${escapeHtml(label)}"></option>`);
    }
    dl.innerHTML = options.join("");
  }
  _populateStationSelect("md-station-id", schedulerUiState.stations, "Không phát loa (chỉ lưu bản văn riêng tư)");
  _populateStationSelect("md-run-station", schedulerUiState.stations, "Mặc định theo cấu hình Morning Digest");
  _populateStationSelect("sched-new-station", schedulerUiState.stations, "Không phát loa (chỉ lưu nhật ký)");
}

function renderMorningDigestPreview(run) {
  const metaEl = $("md-latest-meta");
  const fullEl = $("md-latest-full");
  const spokenEl = $("md-latest-spoken");
  if (!metaEl || !fullEl || !spokenEl) return;
  if (!run) {
    metaEl.textContent = "Chưa có lượt chạy Morning Digest nào.";
    fullEl.textContent = "Chưa có dữ liệu.";
    spokenEl.textContent = "Chưa có dữ liệu.";
    return;
  }
  metaEl.textContent = `${formatTime(run.finished_at || run.started_at)} · ${run.status || "completed"} · trigger=${run.trigger || "—"}`;
  fullEl.textContent = run.full_output || "(Trống)";
  spokenEl.textContent = run.spoken_text || "(Không phát loa / chưa có lời đọc)";
}

function renderMorningDigestForm(md) {
  if (!md) return;
  if ($("md-enabled")) $("md-enabled").checked = Boolean(md.enabled);
  if ($("md-daily-time")) $("md-daily-time").value = md.daily_time || "07:00";
  if ($("md-timezone")) $("md-timezone").value = md.timezone || "Asia/Ho_Chi_Minh";
  let stationValue = md.station_id || "";
  if (!md.configured && !stationValue && schedulerUiState.stations.length) {
    const onlineStation = schedulerUiState.stations.find((s) => s && s.online && s.station_id);
    stationValue = String((onlineStation || schedulerUiState.stations[0])?.station_id || "");
  }
  _populateStationSelect(
    "md-station-id",
    schedulerUiState.stations,
    "Không phát loa (chỉ lưu bản văn riêng tư)",
    stationValue
  );
  if ($("md-allow-personal")) {
    $("md-allow-personal").checked = Boolean(md.allow_personal_spoken_digest);
  }
  if ($("md-include-news")) $("md-include-news").checked = Boolean(md.include_news);
  if ($("md-rss-feeds")) {
    const feeds = Array.isArray(md.rss_feeds) ? md.rss_feeds : [];
    $("md-rss-feeds").value = feeds.join("\n");
  }
  if ($("md-news-query")) $("md-news-query").value = md.news_query || "";
  const metaEl = $("md-settings-meta");
  if (metaEl) {
    const stationNote = md.station_id ? ` · Loa: ${md.station_id}` : " · Chưa chọn loa phát";
    metaEl.textContent = md.configured
      ? `Cron: ${md.schedule_value} · Lần chạy tới: ${formatTime(md.next_run_at)} · Gần nhất: ${formatTime(md.last_run_at)}${stationNote}`
      : "Chưa lưu lịch Morning Digest (đang dùng mặc định 07:00).";
  }
  renderMorningDigestPreview(md.latest_run || null);
}

function renderScheduledRoutines(routines) {
  const tbody = $("sched-routines-tbody");
  if (!tbody) return;
  schedulerUiState.routinesById = new Map((routines || []).map((r) => [r.id, r]));
  if (!routines || !routines.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted">Chưa có Scheduled Routine nào.</td></tr>`;
    return;
  }
  tbody.innerHTML = routines
    .map((r) => {
      const isPaused = r.status === "paused";
      const toggleLabel = isPaused ? "Tiếp tục" : "Tạm dừng";
      const nextStatus = isPaused ? "active" : "paused";
      const latestRun = r.latest_run;
      const latestLine = latestRun
        ? `Gần nhất: ${escapeHtml(formatTime(latestRun.finished_at || latestRun.started_at))} ${routineStatusBadge(
            latestRun.status
          )}`
        : `<span class="muted">Chưa chạy</span>`;
      const promptHint =
        r.kind === "prompt" && r.prompt
          ? `<div class="small muted">${escapeHtml(String(r.prompt).slice(0, 100))}</div>`
          : "";
      return `
      <tr>
        <td>
          <strong>${escapeHtml(r.name)}</strong>
          <div><span class="badge badge-neutral">${escapeHtml(r.kind)}</span> <code class="small">${escapeHtml(
            r.id
          )}</code></div>
          ${promptHint}
        </td>
        <td><code>${escapeHtml(r.user_id)}</code></td>
        <td class="small">
          <div><span class="badge badge-neutral">${escapeHtml(r.schedule_type)}</span> <code>${escapeHtml(
            r.schedule_value
          )}</code></div>
          <div class="muted">${escapeHtml(r.timezone)}</div>
        </td>
        <td class="small">
          <div>${routineStatusBadge(r.status)}</div>
          <div>Kế tiếp: ${escapeHtml(formatTime(r.next_run_at))}</div>
          <div>${latestLine}</div>
        </td>
        <td class="small">
          ${r.station_id ? `<code>${escapeHtml(r.station_id)}</code>` : `<span class="muted">—</span>`}
          ${
            r.allow_personal_spoken_digest
              ? `<div><span class="badge badge-warn">Đọc cá nhân: BẬT</span></div>`
              : ""
          }
        </td>
        <td class="row wrap gap-sm">
          ${
            r.kind === "prompt"
              ? `<button type="button" class="btn btn-secondary btn-sm act-sched-edit" data-rid="${escapeHtml(
                  r.id
                )}">Sửa</button>`
              : ""
          }
          <button type="button" class="btn btn-secondary btn-sm act-sched-toggle" data-rid="${escapeHtml(
            r.id
          )}" data-next-status="${escapeHtml(nextStatus)}">${toggleLabel}</button>
          <button type="button" class="btn btn-primary btn-sm act-sched-run" data-rid="${escapeHtml(
            r.id
          )}">Chạy ngay</button>
          <button type="button" class="btn btn-secondary btn-sm act-sched-logs" data-rid="${escapeHtml(
            r.id
          )}" data-rname="${escapeHtml(r.name)}">Nhật ký</button>
          <button type="button" class="btn btn-danger btn-sm act-sched-delete" data-rid="${escapeHtml(
            r.id
          )}" data-rname="${escapeHtml(r.name)}">Xóa</button>
        </td>
      </tr>`;
    })
    .join("");
}

async function loadRoutineLogs(routineId, routineName = "") {
  const panel = $("sched-logs-panel");
  const titleEl = $("sched-logs-title");
  const tbody = $("sched-logs-tbody");
  if (!panel || !tbody) return;
  schedulerUiState.selectedLogsRoutineId = routineId;
  schedulerUiState.selectedLogsRoutineName = routineName;
  const data = await apiFetch(`/api/v1/owner/routines/${encodeURIComponent(routineId)}/logs`);
  const logs = data.logs || [];
  if (titleEl) {
    titleEl.textContent = `Nhật ký thực thi: ${routineName || routineId} (${logs.length} lượt gần nhất)`;
  }
  tbody.innerHTML = logs.length
    ? logs
        .map(
          (log) => `
          <tr>
            <td class="small">${escapeHtml(formatTime(log.finished_at || log.started_at))}</td>
            <td><span class="badge badge-neutral">${escapeHtml(log.trigger)}</span></td>
            <td>${routineStatusBadge(log.status)}</td>
            <td class="small"><pre class="code-block code-block-sm">${escapeHtml(log.full_output || "")}</pre></td>
            <td class="small"><pre class="code-block code-block-sm">${escapeHtml(log.spoken_text || "")}</pre></td>
            <td class="small">${log.error ? `<span class="badge badge-danger">${escapeHtml(log.error)}</span>` : "—"}</td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="6" class="muted">Chưa có lịch sử chạy cho Scheduled Routine này.</td></tr>`;
  panel.classList.remove("hidden");
}

async function loadSchedulerTab() {
  const [md, routinesData, stationsData] = await Promise.all([
    apiFetch("/api/v1/owner/morning-digest"),
    apiFetch("/api/v1/owner/routines"),
    apiFetch("/api/v1/voice-station/stations").catch(() => ({ stations: [] })),
  ]);
  populateSchedulerStationsDatalist(stationsData.stations || []);
  renderMorningDigestForm(md);
  renderScheduledRoutines(routinesData.routines || []);
  if (schedulerUiState.selectedLogsRoutineId) {
    const stillExists = (routinesData.routines || []).some(
      (r) => r.id === schedulerUiState.selectedLogsRoutineId
    );
    if (stillExists) {
      await loadRoutineLogs(
        schedulerUiState.selectedLogsRoutineId,
        schedulerUiState.selectedLogsRoutineName
      );
    } else {
      schedulerUiState.selectedLogsRoutineId = "";
      $("sched-logs-panel")?.classList.add("hidden");
    }
  }
}

function bindSchedulerEvents() {
  const mdForm = $("md-settings-form");
  if (!mdForm) return;

  $("sched-refresh-btn")?.addEventListener("click", async () => {
    try {
      await loadSchedulerTab();
      showToast("Đã làm mới cấu hình Morning Digest và danh sách Scheduled Routine.");
    } catch (err) {
      showToast(`Lỗi làm mới lịch tự động: ${err.message}`);
    }
  });

  mdForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const dailyTime = $("md-daily-time").value.trim();
    if (!/^\d{2}:\d{2}$/.test(dailyTime)) {
      setInlineFeedback("md-settings-feedback", "Giờ phát không hợp lệ (cần định dạng HH:MM).", "danger");
      return;
    }
    const rawRss = $("md-rss-feeds") ? $("md-rss-feeds").value : "";
    const rssFeeds = rawRss
      .split(/[\r\n,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const payload = {
      enabled: $("md-enabled").checked,
      daily_time: dailyTime,
      timezone: $("md-timezone").value.trim() || "Asia/Ho_Chi_Minh",
      station_id: $("md-station-id").value.trim(),
      allow_personal_spoken_digest: $("md-allow-personal").checked,
      include_news: $("md-include-news").checked,
      rss_feeds: rssFeeds,
      news_query: $("md-news-query").value.trim(),
    };
    try {
      const saved = await apiFetch("/api/v1/owner/morning-digest", {
        method: "PUT",
        body: payload,
      });
      renderMorningDigestForm(saved);
      setInlineFeedback(
        "md-settings-feedback",
        `Đã lưu Morning Digest (${saved.enabled ? "Bật" : "Tạm dừng"} · ${saved.daily_time || saved.schedule_value} · ${saved.timezone}).`,
        "ok"
      );
      showToast("Đã lưu cấu hình Morning Digest.");
      await loadSchedulerTab();
    } catch (err) {
      setInlineFeedback("md-settings-feedback", `Lỗi lưu Morning Digest: ${err.message}`, "danger");
      showToast(`Lỗi lưu Morning Digest: ${err.message}`);
    }
  });

  $("md-run-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("md-run-now-btn");
    const resBox = $("md-run-result");
    const speak = $("md-run-speak").checked;
    const forceSpeak = Boolean($("md-run-force-speak")?.checked);
    const stationOverride = $("md-run-station").value.trim() || null;

    btn.disabled = true;
    resBox.className = "alert alert-neutral";
    resBox.textContent = "Đang tổng hợp Morning Digest...";
    try {
      const res = await apiFetch("/api/v1/owner/morning-digest/run", {
        method: "POST",
        body: { speak, force_speak: forceSpeak, station_id: stationOverride },
      });
      const scopeCls = res.privacy_scope === "user_opted_in" ? "badge-warn" : "badge-neutral";
      const quietSuppressed = res.status === "suppressed_quiet_hours";
      const playbackBadge = res.playback_queued
        ? `<span class="badge badge-ok">Đã xếp hàng phát loa (${escapeHtml(res.station_id || "station")})</span>`
        : quietSuppressed
          ? `<span class="badge badge-warn">Tạm hoãn loa do khung giờ yên tĩnh</span>`
          : `<span class="badge badge-neutral">Chỉ xem trước văn bản</span>`;
      resBox.className = "alert alert-ok";
      resBox.innerHTML = `
        <div class="row wrap gap-sm">
          <strong>Đã chạy thử Morning Digest</strong>
          ${playbackBadge}
          <span class="badge ${scopeCls}">privacy_scope: ${escapeHtml(res.privacy_scope || "shared_room")}</span>
        </div>
      `;
      showToast(
        res.playback_queued
          ? `Đã phát thử Morning Digest tới '${res.station_id}'.`
          : quietSuppressed
            ? "Đã tạo Morning Digest (loa tạm hoãn do khung giờ yên tĩnh)."
            : "Đã tạo bản xem trước Morning Digest."
      );
      await loadSchedulerTab();
      renderMorningDigestPreview({
        finished_at: new Date().toISOString(),
        status: res.status || "completed",
        trigger: "test",
        full_output: res.full_output || "",
        spoken_text: res.spoken_text || "",
      });
    } catch (err) {
      resBox.className = "alert alert-danger";
      resBox.textContent = `Không thể chạy thử Morning Digest: ${err.message}`;
      showToast(`Lỗi chạy thử Morning Digest: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });

  $("sched-edit-cancel-btn")?.addEventListener("click", () => {
    resetScheduledRoutineForm();
  });

  $("sched-create-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const editId = schedulerUiState.editingRoutineId;
    const baseFields = {
      name: $("sched-new-name").value.trim(),
      schedule_type: $("sched-new-type").value,
      schedule_value: $("sched-new-value").value.trim(),
      timezone: $("sched-new-tz").value.trim() || "Asia/Ho_Chi_Minh",
      station_id: $("sched-new-station").value.trim(),
      prompt: $("sched-new-prompt").value.trim(),
    };
    try {
      if (editId) {
        await apiFetch(`/api/v1/owner/routines/${encodeURIComponent(editId)}`, {
          method: "PATCH",
          body: baseFields,
        });
        resetScheduledRoutineForm();
        showToast(`Đã cập nhật Scheduled Routine '${baseFields.name}'.`);
      } else {
        const payload = {
          user_id: $("sched-new-user").value || "owner",
          kind: "prompt",
          ...baseFields,
        };
        await apiFetch("/api/v1/owner/routines", { method: "POST", body: payload });
        resetScheduledRoutineForm();
        showToast(`Đã tạo Scheduled Routine '${payload.name}'.`);
      }
      await loadSchedulerTab();
    } catch (err) {
      showToast(
        editId
          ? `Lỗi cập nhật Scheduled Routine: ${err.message}`
          : `Lỗi tạo Scheduled Routine: ${err.message}`
      );
    }
  });

  $("sched-routines-tbody")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const rid = btn.dataset.rid;
    if (!rid) return;
    try {
      if (btn.classList.contains("act-sched-edit")) {
        const routine = schedulerUiState.routinesById.get(rid);
        if (routine) startEditScheduledRoutine(routine);
      } else if (btn.classList.contains("act-sched-toggle")) {
        const nextStatus = btn.dataset.nextStatus;
        await apiFetch(`/api/v1/owner/routines/${encodeURIComponent(rid)}`, {
          method: "PATCH",
          body: { status: nextStatus },
        });
        showToast(nextStatus === "paused" ? "Đã tạm dừng Scheduled Routine." : "Đã kích hoạt lại Scheduled Routine.");
        await loadSchedulerTab();
      } else if (btn.classList.contains("act-sched-run")) {
        btn.disabled = true;
        const res = await apiFetch(`/api/v1/owner/routines/${encodeURIComponent(rid)}/run`, {
          method: "POST",
          body: { force_speak: true },
        });
        const runStatus = res.run_log?.status || "completed";
        const stationName = res.routine?.station_id || "";
        const msg = res.playback_queued
          ? `Đã chạy và phát loa tới '${stationName}' (${runStatus}).`
          : !stationName
            ? `Đã chạy (${runStatus}), nhưng chưa chọn Voice Station nên không phát loa.`
            : `Đã chạy Scheduled Routine (${runStatus}).`;
        showToast(msg);
        await loadSchedulerTab();
        await loadRoutineLogs(rid, res.routine?.name || rid);
      } else if (btn.classList.contains("act-sched-logs")) {
        await loadRoutineLogs(rid, btn.dataset.rname || rid);
      } else if (btn.classList.contains("act-sched-delete")) {
        const rname = btn.dataset.rname || rid;
        if (!confirm(`Xóa Scheduled Routine '${rname}' cùng toàn bộ lịch sử chạy?`)) return;
        await apiFetch(`/api/v1/owner/routines/${encodeURIComponent(rid)}`, {
          method: "DELETE",
        });
        if (schedulerUiState.editingRoutineId === rid) {
          resetScheduledRoutineForm();
        }
        showToast(`Đã xóa Scheduled Routine '${rname}'.`);
        await loadSchedulerTab();
      }
    } catch (err) {
      showToast(`Lỗi thao tác Scheduled Routine: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });

  $("sched-logs-close-btn")?.addEventListener("click", () => {
    schedulerUiState.selectedLogsRoutineId = "";
    $("sched-logs-panel")?.classList.add("hidden");
  });
}

/* ---------------- 11. EXTERNAL CONNECTORS (GOOGLE) ---------------- */

const connectorUiState = {
  lastStatus: null,
};

function renderGoogleConnectorStatus(data) {
  if (!data) return;
  connectorUiState.lastStatus = data;

  const badge = $("conn-google-status-badge");
  const emailEl = $("conn-google-account-email");
  const metaEl = $("conn-google-meta");
  const errEl = $("conn-google-last-error");
  const scopesEl = $("conn-google-scope-badges");
  const clientMetaEl = $("conn-google-client-meta");
  const secretInput = $("conn-google-client-secret");
  const redirectInput = $("conn-google-redirect-uri");
  const callbackPreview = $("conn-google-callback-preview");
  const connectBtn = $("conn-google-connect-btn");
  const testBtn = $("conn-google-test-btn");
  const disconnectBtn = $("conn-google-disconnect-btn");

  const statusVal = String(data.status || "disconnected").toLowerCase();
  if (badge) {
    if (data.connected && statusVal === "connected") {
      badge.className = "badge badge-ok";
      badge.textContent = "Đã kết nối";
    } else if (statusVal === "needs_reconnect") {
      badge.className = "badge badge-warn";
      badge.textContent = "Cần kết nối lại";
    } else {
      badge.className = "badge badge-neutral";
      badge.textContent = "Chưa kết nối";
    }
  }

  if (emailEl) {
    emailEl.textContent = data.account_email
      ? `Tài khoản Google: ${data.account_email}`
      : data.connected
        ? "Đã kết nối tài khoản Google"
        : "Chưa liên kết tài khoản Google";
  }

  if (scopesEl) {
    const badges = Array.isArray(data.scope_badges) && data.scope_badges.length
      ? data.scope_badges
      : [
          { label: "Google Calendar (2 chiều)", granted: false },
          { label: "Google Tasks (2 chiều)", granted: false },
          { label: "Gmail (Chỉ đọc — Taint Lock)", granted: false },
        ];
    scopesEl.innerHTML = badges
      .map((item) => {
        const cls = item.granted ? "badge-ok" : "badge-neutral";
        const prefix = item.granted ? "✓ " : "";
        return `<span class="badge ${cls}">${escapeHtml(prefix + (item.label || item.key || ""))}</span>`;
      })
      .join("");
  }

  if (metaEl) {
    const parts = [];
    parts.push(
      data.client_configured
        ? `OAuth Client: ${data.client_id_hint || "Đã cấu hình"} (${data.client_source || "store"})`
        : "OAuth Client: Chưa cấu hình"
    );
    if (data.token_expires_at) {
      parts.push(`Token hết hạn: ${formatTime(data.token_expires_at)}`);
    }
    if (data.updated_at) {
      parts.push(`Cập nhật: ${formatTime(data.updated_at)}`);
    }
    metaEl.textContent = parts.join(" · ");
  }

  if (errEl) {
    const lastErr = String(data.last_error || "").trim();
    errEl.textContent = lastErr ? `Lỗi gần nhất: ${lastErr}` : "";
    errEl.classList.toggle("hidden", !lastErr);
  }

  if (clientMetaEl) {
    clientMetaEl.textContent = data.client_configured
      ? `Đã lưu mã hóa (${data.client_id_hint || "Client ID"} · nguồn: ${data.client_source || "store"}).`
      : "Chưa lưu thông tin OAuth Client.";
  }

  if (secretInput) {
    secretInput.placeholder = data.client_configured
      ? "Đã lưu mã hóa (nhập lại Client Secret mới nếu muốn cập nhật)"
      : "Nhập Client Secret từ Google Cloud Console...";
  }

  const effectiveRedirect =
    data.effective_redirect_uri ||
    data.redirect_uri ||
    `${window.location.origin}/api/v1/owner/connectors/google/oauth/callback`;
  if (redirectInput) {
    if (redirectInput !== document.activeElement && redirectInput.dataset.dirty !== "1") {
      redirectInput.value = data.redirect_uri || "";
    }
    redirectInput.placeholder = effectiveRedirect;
  }
  if (callbackPreview) {
    callbackPreview.textContent = effectiveRedirect;
  }

  if (connectBtn) {
    connectBtn.disabled = !data.client_configured;
    connectBtn.title = data.client_configured
      ? "Mở luồng ủy quyền Google OAuth 2.0 (PKCE)"
      : "Cần lưu Google OAuth Client ID và Client Secret trước";
  }
  if (testBtn) {
    testBtn.disabled = !data.connected;
  }
  if (disconnectBtn) {
    disconnectBtn.disabled = !data.connected && statusVal !== "needs_reconnect";
  }
}

function renderGoogleConnectorTestResult(res) {
  const box = $("conn-google-test-result");
  if (!box || !res) return;
  const serviceMeta = [
    { key: "calendar", label: "Google Calendar (2 chiều)" },
    { key: "tasks", label: "Google Tasks (2 chiều)" },
    { key: "gmail", label: "Gmail (Chỉ đọc — Taint Lock)" },
  ];
  const cards = serviceMeta
    .map(({ key, label }) => {
      const entry = res[key] || res.services?.[key] || { ok: false, error: "Chưa kiểm tra" };
      const ok = Boolean(entry.ok);
      const badgeCls = ok ? "badge-ok" : "badge-danger";
      const badgeText = ok ? "Hoạt động" : "Lỗi";
      const detail = ok
        ? `Đã đọc mẫu thành công (${Number(entry.sample_count ?? 0)} mục)`
        : String(entry.error || "Không kết nối được");
      return `
        <div class="connector-service-card">
          <div class="row between gap-sm">
            <strong>${escapeHtml(label)}</strong>
            <span class="badge ${badgeCls}">${escapeHtml(badgeText)}</span>
          </div>
          <div class="small muted">${escapeHtml(detail)}</div>
        </div>`;
    })
    .join("");
  const summaryCls = res.ok ? "alert-ok" : "alert-warn";
  const summaryText = res.ok
    ? "Tất cả 3 dịch vụ Google External Connector đều kết nối thành công."
    : res.needs_reconnect
      ? "Phiên Google OAuth cần kết nối lại (needs_reconnect)."
      : "Một số dịch vụ Google gặp lỗi khi kiểm tra kết nối.";
  box.innerHTML = `
    <div class="alert ${summaryCls}">${escapeHtml(summaryText)}</div>
    <div class="connector-service-grid">${cards}</div>
  `;
  box.classList.remove("hidden");
}

async function loadConnectorsTab() {
  const data = await apiFetch("/api/v1/owner/connectors/google/status");
  renderGoogleConnectorStatus(data);
}

function bindConnectorEvents() {
  const configForm = $("conn-google-config-form");
  if (!configForm) return;

  $("conn-google-redirect-uri")?.addEventListener("input", (e) => {
    e.target.dataset.dirty = "1";
  });

  $("conn-refresh-btn")?.addEventListener("click", async () => {
    try {
      await loadConnectorsTab();
      showToast("Đã làm mới trạng thái External Connector (Google).");
    } catch (err) {
      showToast(`Lỗi làm mới kết nối Google: ${err.message}`);
    }
  });

  $("conn-google-copy-redirect-btn")?.addEventListener("click", async () => {
    const uri = $("conn-google-callback-preview")?.textContent?.trim() || "";
    if (!uri) return;
    try {
      await navigator.clipboard.writeText(uri);
      showToast("Đã sao chép Redirect URI loopback.");
    } catch {
      showToast("Không thể truy cập clipboard tự động; hãy bôi đen và sao chép thủ công.");
    }
  });

  configForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const clientId = $("conn-google-client-id").value.trim();
    const clientSecret = $("conn-google-client-secret").value.trim();
    const redirectUri = $("conn-google-redirect-uri").value.trim();
    if (!clientId || !clientSecret) {
      setInlineFeedback(
        "conn-google-config-feedback",
        "Client ID và Client Secret không được để trống.",
        "danger"
      );
      return;
    }
    const saveBtn = $("conn-google-save-config-btn");
    saveBtn.disabled = true;
    try {
      const saved = await apiFetch("/api/v1/owner/connectors/google/config", {
        method: "PUT",
        body: {
          client_id: clientId,
          client_secret: clientSecret,
          redirect_uri: redirectUri,
        },
      });
      $("conn-google-client-id").value = "";
      $("conn-google-client-secret").value = "";
      const redirectEl = $("conn-google-redirect-uri");
      if (redirectEl) delete redirectEl.dataset.dirty;
      renderGoogleConnectorStatus(saved);
      setInlineFeedback(
        "conn-google-config-feedback",
        `Đã lưu mã hóa OAuth Client (${saved.client_id_hint || "OK"}) và ghi sổ Receipt.`,
        "ok"
      );
      showToast("Đã lưu cấu hình Google OAuth mã hóa an toàn.");
    } catch (err) {
      setInlineFeedback("conn-google-config-feedback", `Lỗi lưu cấu hình OAuth: ${err.message}`, "danger");
      showToast(`Lỗi lưu cấu hình OAuth: ${err.message}`);
    } finally {
      saveBtn.disabled = false;
    }
  });

  $("conn-google-connect-btn")?.addEventListener("click", async () => {
    const btn = $("conn-google-connect-btn");
    const feedback = $("conn-google-oauth-feedback");
    btn.disabled = true;
    try {
      const customRedirect = $("conn-google-redirect-uri")?.value.trim() || null;
      const body = customRedirect ? { redirect_uri: customRedirect } : {};
      const res = await apiFetch("/api/v1/owner/connectors/google/oauth/start", {
        method: "POST",
        body,
      });
      if (typeof res.auth_url !== "string" || !res.auth_url.startsWith("https://accounts.google.com/")) {
        throw new Error("URL ủy quyền Google OAuth không hợp lệ.");
      }
      if (feedback) {
        feedback.className = "alert alert-neutral";
        feedback.textContent =
          "Đang chuyển tới trang đăng nhập Google OAuth... Sau khi chấp thuận, trang sẽ tự quay lại Owner Console.";
        feedback.classList.remove("hidden");
      }
      const popup = window.open(res.auth_url, "_blank", "noopener,noreferrer");
      if (!popup) {
        window.location.assign(res.auth_url);
      } else {
        showToast("Đã mở cửa sổ ủy quyền Google OAuth.");
      }
    } catch (err) {
      setInlineFeedback("conn-google-oauth-feedback", `Không thể bắt đầu OAuth: ${err.message}`, "danger");
      showToast(`Lỗi khởi tạo Google OAuth: ${err.message}`);
    } finally {
      btn.disabled = !connectorUiState.lastStatus?.client_configured;
    }
  });

  $("conn-google-test-btn")?.addEventListener("click", async () => {
    const btn = $("conn-google-test-btn");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/v1/owner/connectors/google/test", {
        method: "POST",
      });
      renderGoogleConnectorTestResult(res);
      await loadConnectorsTab();
      showToast(
        res.ok
          ? "Kiểm tra kết nối Google thành công (Calendar, Tasks, Gmail)."
          : "Kiểm tra kết nối Google phát hiện lỗi; xem chi tiết từng dịch vụ."
      );
    } catch (err) {
      setInlineFeedback("conn-google-oauth-feedback", `Lỗi kiểm tra kết nối: ${err.message}`, "danger");
      showToast(`Lỗi kiểm tra kết nối Google: ${err.message}`);
    } finally {
      btn.disabled = !connectorUiState.lastStatus?.connected;
    }
  });

  $("conn-google-disconnect-btn")?.addEventListener("click", async () => {
    if (
      !confirm(
        "Ngắt kết nối Google External Connector và xóa sạch toàn bộ OAuth token đã mã hóa của Owner?"
      )
    ) {
      return;
    }
    const btn = $("conn-google-disconnect-btn");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/v1/owner/connectors/google", {
        method: "DELETE",
      });
      $("conn-google-test-result")?.classList.add("hidden");
      setInlineFeedback(
        "conn-google-oauth-feedback",
        "Đã ngắt kết nối và xóa sạch OAuth token Google mã hóa.",
        "ok"
      );
      renderGoogleConnectorStatus(res);
      showToast("Đã ngắt kết nối Google External Connector.");
    } catch (err) {
      setInlineFeedback("conn-google-oauth-feedback", `Lỗi ngắt kết nối: ${err.message}`, "danger");
      showToast(`Lỗi ngắt kết nối Google: ${err.message}`);
    } finally {
      const st = connectorUiState.lastStatus;
      btn.disabled = !(st?.connected || st?.status === "needs_reconnect");
    }
  });

  window.addEventListener("focus", () => {
    if (state.token && state.activeTab === "connectors") {
      loadConnectorsTab().catch(() => {});
    }
  });
}

/* ---------------- 12. DESKTOP AUTOMATION (AGENT-DESKTOP / DESKTOP NODES) ---------------- */

function parseDesktopAllowedApps(raw) {
  return String(raw || "")
    .split(/[\n,;]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function renderDesktopNodes(nodes) {
  const tbody = $("desk-nodes-tbody");
  if (!tbody) return;
  const list = Array.isArray(nodes) ? nodes : [];
  if (!list.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted small">Chưa có Desktop Node nào được ghép nối. Bấm <strong>Tạo mã ghép nối PC</strong> bên dưới để kết nối PC đầu tiên.</td></tr>`;
    return;
  }

  tbody.innerHTML = list
    .map((node) => {
      const nodeId = String(node.node_id || "");
      const name = String(node.name || nodeId || "PC");
      const hostname = String(node.hostname || "").trim();
      const platform = String(node.platform || "").trim();
      const isRevoked = String(node.status || "") === "revoked";
      const isOnline = Boolean(node.online) && !isRevoked;

      const connBadge = isRevoked
        ? `<span class="badge badge-danger">Đã thu hồi</span>`
        : isOnline
          ? `<span class="badge badge-ok">Online</span>`
          : `<span class="badge badge-neutral">Offline</span>`;

      let healthBadge = "";
      if (isRevoked) {
        healthBadge = `<span class="badge badge-neutral">Đã vô hiệu</span>`;
      } else if (!node.binary_available) {
        healthBadge = `<span class="badge badge-warn">Binary: Chưa cài</span>`;
      } else if (node.driver_healthy === true) {
        healthBadge = `<span class="badge badge-ok">Binary &amp; Driver OS: Sẵn sàng</span>`;
      } else if (node.driver_healthy === false) {
        healthBadge = `<span class="badge badge-danger">Driver OS lỗi</span>`;
      } else {
        healthBadge = `<span class="badge badge-neutral">Binary: Sẵn sàng (chưa kiểm tra driver)</span>`;
      }

      const errSnippet =
        !isRevoked && node.driver_error
          ? `<div class="small muted">${escapeHtml(String(node.driver_error))}</div>`
          : "";
      const hostInfo = [hostname, platform].filter(Boolean).join(" · ") || "—";
      const seenText = node.last_seen_at ? formatTime(node.last_seen_at) : "—";
      const safeIdAttr = escapeHtml(nodeId);

      return `
        <tr>
          <td>
            <div><strong>${escapeHtml(name)}</strong></div>
            <div class="small muted"><code>${escapeHtml(nodeId)}</code></div>
          </td>
          <td class="small">${escapeHtml(hostInfo)}</td>
          <td>${connBadge}</td>
          <td>${healthBadge}${errSnippet}</td>
          <td class="small muted">${escapeHtml(seenText)}</td>
          <td>
            <div class="desktop-node-actions">
              <button type="button" class="btn btn-secondary btn-sm" data-desk-action="test" data-node-id="${safeIdAttr}" ${
        !isOnline || isRevoked ? "disabled" : ""
      }>Kiểm tra</button>
              <button type="button" class="btn btn-danger btn-sm" data-desk-action="kill" data-node-id="${safeIdAttr}" ${
        isRevoked ? "disabled" : ""
      }>Kill Switch</button>
              <button type="button" class="btn btn-danger btn-sm" data-desk-action="revoke" data-node-id="${safeIdAttr}" ${
        isRevoked ? "disabled" : ""
      }>Thu hồi</button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

function renderDesktopPairingCode(res) {
  const box = $("desk-pair-result");
  const codeEl = $("desk-pair-code");
  const expEl = $("desk-pair-expires");
  const cmdEl = $("desk-pair-cmd");
  if (!box || !res) return;

  if (codeEl) codeEl.textContent = String(res.code || "");
  if (expEl) expEl.textContent = res.expires_at ? formatTime(res.expires_at) : "—";
  if (cmdEl) cmdEl.textContent = String(res.pair_command || "");
  box.classList.remove("hidden");
}

function formatDesktopScopeSummary(isFullControl, count) {
  return isFullControl
    ? "Toàn quyền mọi ứng dụng trên PC (qua HIGH Approval Request)"
    : `Giới hạn ${count} ứng dụng trong allowlist`;
}

function renderDesktopStatus(data, { forceFormSync = false } = {}) {
  if (!data) return;

  const enabledBadge = $("desk-enabled-badge");
  const nodesBadge = $("desk-nodes-badge");
  const nodesSummaryEl = $("desk-nodes-summary");
  const binaryBadge = $("desk-binary-badge");
  const policyModeBadge = $("desk-policy-mode-badge");
  const toolCountsEl = $("desk-tool-counts");
  const metaEl = $("desk-meta");
  const binaryErrEl = $("desk-binary-error");
  const configMetaEl = $("desk-config-meta");
  const toolDetailEl = $("desk-curated-tools-detail");
  const enabledInput = $("desk-enabled-checkbox");
  const appsInput = $("desk-allowed-apps");

  const isEnabled = Boolean(data.enabled);
  const binAvail = Boolean(data.binary_available);
  const allowedAppsList = Array.isArray(data.allowed_apps) ? data.allowed_apps : [];
  const isFullControl =
    typeof data.full_control_mode === "boolean"
      ? data.full_control_mode
      : allowedAppsList.length === 0;
  const onlineCount = Number(data.online_node_count || 0);
  const pairedCount = Number(data.paired_node_count || 0);
  const nodesLabel = `${onlineCount}/${pairedCount} PC đang online`;

  if (enabledBadge) {
    enabledBadge.className = `badge ${isEnabled ? "badge-ok" : "badge-neutral"}`;
    enabledBadge.textContent = isEnabled ? "Đang bật" : "Tắt mặc định";
  }

  if (policyModeBadge) {
    policyModeBadge.className = `badge ${isFullControl ? "badge-warn" : "badge-ok"}`;
    policyModeBadge.textContent = isFullControl
      ? "Toàn quyền mọi ứng dụng (allowlist trống)"
      : `Giới hạn allowlist: ${allowedAppsList.length} ứng dụng`;
  }

  if (nodesBadge) {
    nodesBadge.className = `badge ${onlineCount > 0 ? "badge-ok" : "badge-neutral"}`;
    nodesBadge.textContent = nodesLabel;
  }

  if (nodesSummaryEl) {
    nodesSummaryEl.textContent = nodesLabel;
  }

  if (binaryBadge) {
    if (onlineCount === 0) {
      binaryBadge.className = "badge badge-neutral";
      binaryBadge.textContent = "Chưa có PC online";
    } else if (!binAvail) {
      binaryBadge.className = "badge badge-warn";
      binaryBadge.textContent = "Binary: Chưa cài";
    } else if (data.driver_healthy === true) {
      binaryBadge.className = "badge badge-ok";
      binaryBadge.textContent = "Binary & Driver OS: Sẵn sàng";
    } else if (data.driver_healthy === false) {
      binaryBadge.className = "badge badge-danger";
      binaryBadge.textContent = "Driver OS lỗi";
    } else {
      binaryBadge.className = "badge badge-neutral";
      binaryBadge.textContent = "Binary: Sẵn sàng (chưa kiểm tra driver)";
    }
  }

  const obsTools = Array.isArray(data.curated_observation_tools)
    ? data.curated_observation_tools
    : [];
  const actTools = Array.isArray(data.curated_action_tools)
    ? data.curated_action_tools
    : [];
  if (toolCountsEl) {
    toolCountsEl.textContent = `${obsTools.length || 4} công cụ quan sát · ${
      actTools.length || 7
    } công cụ thao tác (không mở 60 lệnh thô)`;
  }

  if (toolDetailEl) {
    const obsList = obsTools.map((t) => `<code>${escapeHtml(t)}</code>`).join(", ");
    const actList = actTools.map((t) => `<code>${escapeHtml(t)}</code>`).join(", ");
    toolDetailEl.innerHTML =
      `<div><strong>Quan sát (LOW + Taint Lock):</strong> ${obsList || "—"}</div>` +
      `<div><strong>Thao tác (HIGH Approval Request):</strong> ${actList || "—"}</div>`;
  }

  if (metaEl) {
    const parts = [
      `Desktop Nodes: ${nodesLabel}`,
      `Phạm vi ứng dụng: ${formatDesktopScopeSummary(isFullControl, allowedAppsList.length)}`,
    ];
    if (data.last_kill_switch_at) {
      parts.push(`Kill Switch gần nhất: ${formatTime(data.last_kill_switch_at)}`);
    }
    metaEl.textContent = parts.join(" · ");
  }

  if (configMetaEl) {
    configMetaEl.textContent = data.updated_at
      ? `Cập nhật gần nhất: ${formatTime(data.updated_at)}${
          data.updated_by ? ` (${data.updated_by})` : ""
        }`
      : "Cấu hình đang ở trạng thái mặc định (tắt).";
  }

  if (binaryErrEl) {
    const errMsg = !binAvail
      ? String(data.binary_error || "").trim()
      : data.driver_healthy === false
        ? String(data.driver_error || "").trim()
        : "";
    binaryErrEl.textContent = errMsg;
    binaryErrEl.classList.toggle("hidden", !errMsg);
  }

  if (
    enabledInput &&
    (forceFormSync || (enabledInput !== document.activeElement && enabledInput.dataset.dirty !== "1"))
  ) {
    enabledInput.checked = isEnabled;
    if (forceFormSync) delete enabledInput.dataset.dirty;
  }

  if (
    appsInput &&
    (forceFormSync || (appsInput !== document.activeElement && appsInput.dataset.dirty !== "1"))
  ) {
    appsInput.value = Array.isArray(data.allowed_apps) ? data.allowed_apps.join("\n") : "";
    if (forceFormSync) delete appsInput.dataset.dirty;
  }

  if (Array.isArray(data.nodes)) {
    renderDesktopNodes(data.nodes);
  }
}

function renderDesktopTestResult(res) {
  const box = $("desk-test-result");
  if (!box || !res) return;

  const ok = Boolean(res.ok);
  const online = Boolean(res.online);
  const binOk = Boolean(res.binary_available);
  const driverOk = Boolean(res.driver_healthy);
  const summaryCls = ok ? "alert-ok" : "alert-warn";
  const nodeTag = res.node_name || res.node_id ? ` [${res.node_name || res.node_id}]` : "";
  const summaryText = `${res.detail || (ok ? "agent-desktop sẵn sàng." : "agent-desktop chưa sẵn sàng.")}${nodeTag}`;

  let driverDetail = "Chưa thể kiểm tra driver trợ năng OS.";
  if (driverOk) {
    if (res.driver_status && typeof res.driver_status === "object") {
      const drv = res.driver_status.driver ? `Driver: ${res.driver_status.driver}` : "Driver trợ năng khỏe mạnh";
      const sess = res.driver_status.session ? ` · Session: ${res.driver_status.session}` : "";
      driverDetail = `${drv}${sess}`;
    } else if (typeof res.driver_status === "string" && res.driver_status.trim()) {
      driverDetail = res.driver_status.trim();
    } else {
      driverDetail = "OS accessibility driver phản hồi khỏe mạnh.";
    }
  } else if (res.driver_error || res.error) {
    driverDetail = String(res.driver_error || res.error);
  }

  const nodeDesc = [res.node_name, res.node_id, res.platform].filter(Boolean).join(" · ") || "Chưa chọn Desktop Node";

  box.innerHTML = `
    <div class="alert ${summaryCls}">${escapeHtml(summaryText)}</div>
    <div class="connector-service-grid">
      <div class="connector-service-card">
        <div class="row between gap-sm">
          <strong>Desktop Node</strong>
          <span class="badge ${online ? "badge-ok" : "badge-danger"}">${escapeHtml(
    online ? "Online" : "Offline"
  )}</span>
        </div>
        <div class="small muted">${escapeHtml(nodeDesc)}</div>
      </div>
      <div class="connector-service-card">
        <div class="row between gap-sm">
          <strong>Binary <code>agent-desktop</code></strong>
          <span class="badge ${binOk ? "badge-ok" : "badge-danger"}">${escapeHtml(
    binOk ? "Sẵn sàng" : "Chưa cài"
  )}</span>
        </div>
        <div class="small muted">${escapeHtml(
          res.binary_resolved || res.driver_error || res.error || res.binary_configured || "agent-desktop"
        )}</div>
      </div>
      <div class="connector-service-card">
        <div class="row between gap-sm">
          <strong>OS Accessibility Driver</strong>
          <span class="badge ${driverOk ? "badge-ok" : "badge-danger"}">${escapeHtml(
    driverOk ? "Hoạt động" : "Chưa sẵn sàng"
  )}</span>
        </div>
        <div class="small muted">${escapeHtml(driverDetail)}</div>
      </div>
    </div>
  `;
  box.classList.remove("hidden");
}

async function loadDesktopTab({ forceFormSync = false } = {}) {
  const statusData = await apiFetch("/api/v1/owner/desktop/status");
  renderDesktopStatus(statusData, { forceFormSync });
}

function bindDesktopEvents() {
  const form = $("desk-config-form");
  if (!form) return;

  $("desk-enabled-checkbox")?.addEventListener("change", (e) => {
    e.target.dataset.dirty = "1";
  });
  $("desk-allowed-apps")?.addEventListener("input", (e) => {
    e.target.dataset.dirty = "1";
  });

  $("desk-refresh-btn")?.addEventListener("click", async () => {
    try {
      await loadDesktopTab();
      showToast("Đã làm mới trạng thái Desktop Nodes (agent-desktop).");
    } catch (err) {
      showToast(`Lỗi làm mới trạng thái desktop: ${err.message}`);
    }
  });

  $("desk-copy-install-btn")?.addEventListener("click", async () => {
    const cmd = $("desk-install-cmd")?.textContent?.trim() || "python -m desktop_node.installer";
    try {
      await navigator.clipboard.writeText(cmd);
      showToast("Đã sao chép lệnh cài đặt agent-desktop.");
    } catch {
      showToast("Không thể truy cập clipboard tự động; hãy sao chép thủ công.");
    }
  });

  $("desk-pair-btn")?.addEventListener("click", async () => {
    const btn = $("desk-pair-btn");
    const nodeName = String($("desk-pair-name")?.value || "").trim();
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/v1/owner/desktop/nodes/pairing-code", {
        method: "POST",
        body: { node_name: nodeName },
      });
      renderDesktopPairingCode(res);
      setInlineFeedback(
        "desk-pair-feedback",
        "Đã tạo mã ghép nối dùng 1 lần (không lưu bản rõ). Chạy lệnh bên dưới trên PC của Owner trước khi hết hạn.",
        "ok"
      );
      showToast("Đã tạo mã ghép nối Desktop Node.");
    } catch (err) {
      setInlineFeedback("desk-pair-feedback", `Lỗi tạo mã ghép nối: ${err.message}`, "danger");
      showToast(`Lỗi tạo mã ghép nối PC: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });

  $("desk-pair-copy-btn")?.addEventListener("click", async () => {
    const cmd = $("desk-pair-cmd")?.textContent?.trim() || "";
    if (!cmd) return;
    try {
      await navigator.clipboard.writeText(cmd);
      showToast("Đã sao chép lệnh ghép nối Desktop Node.");
    } catch {
      showToast("Không thể truy cập clipboard tự động; hãy sao chép thủ công.");
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const saveBtn = $("desk-save-config-btn");
    const enabled = Boolean($("desk-enabled-checkbox")?.checked);
    const allowedApps = parseDesktopAllowedApps($("desk-allowed-apps")?.value || "");

    saveBtn.disabled = true;
    try {
      const saved = await apiFetch("/api/v1/owner/desktop/config", {
        method: "PUT",
        body: {
          enabled,
          allowed_apps: allowedApps,
        },
      });
      renderDesktopStatus(saved, { forceFormSync: true });
      const savedAppsCount = Array.isArray(saved.allowed_apps) ? saved.allowed_apps.length : 0;
      const savedFullControl =
        typeof saved.full_control_mode === "boolean"
          ? saved.full_control_mode
          : savedAppsCount === 0;
      const scopeSummary = formatDesktopScopeSummary(savedFullControl, savedAppsCount);
      setInlineFeedback(
        "desk-config-feedback",
        `Đã lưu cấu hình (${saved.enabled ? "Đang bật" : "Đã tắt"} · ${scopeSummary}) và ghi sổ Receipt.`,
        "ok"
      );
      showToast("Đã lưu cấu hình điều khiển máy tính.");
    } catch (err) {
      setInlineFeedback("desk-config-feedback", `Lỗi lưu cấu hình: ${err.message}`, "danger");
      showToast(`Lỗi lưu cấu hình desktop: ${err.message}`);
    } finally {
      saveBtn.disabled = false;
    }
  });

  $("desk-test-btn")?.addEventListener("click", async () => {
    const btn = $("desk-test-btn");
    btn.disabled = true;
    setInlineFeedback("desk-action-feedback", "Đang kiểm tra Desktop Node, agent-desktop và OS accessibility driver...", "neutral");
    try {
      const res = await apiFetch("/api/v1/owner/desktop/test", {
        method: "POST",
      });
      renderDesktopTestResult(res);
      setInlineFeedback(
        "desk-action-feedback",
        res.ok
          ? "Kiểm tra thành công: Desktop Node, agent-desktop và driver trợ năng sẵn sàng."
          : `Kiểm tra hoàn tất (chưa sẵn sàng): ${res.driver_error || res.error || res.detail || "Vui lòng xem chi tiết bên dưới."}`,
        res.ok ? "ok" : "warn"
      );
      await loadDesktopTab();
      showToast(
        res.ok
          ? "Kiểm tra Desktop Node thành công."
          : "Desktop Node chưa sẵn sàng; xem chi tiết bên dưới."
      );
    } catch (err) {
      setInlineFeedback("desk-action-feedback", `Lỗi kiểm tra agent-desktop: ${err.message}`, "danger");
      showToast(`Lỗi kiểm tra agent-desktop: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });

  $("desk-kill-switch-btn")?.addEventListener("click", async () => {
    const btn = $("desk-kill-switch-btn");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/v1/owner/desktop/kill-switch", {
        method: "POST",
        body: { reason: "owner_console_kill_switch" },
      });
      const enabledInput = $("desk-enabled-checkbox");
      if (enabledInput) {
        delete enabledInput.dataset.dirty;
        enabledInput.checked = false;
      }
      if (res.status) {
        renderDesktopStatus(res.status);
      } else {
        await loadDesktopTab();
      }
      setInlineFeedback(
        "desk-action-feedback",
        res.message || "Đã kích hoạt Kill Switch và tắt điều khiển máy tính.",
        "ok"
      );
      showToast("Đã kích hoạt Ngắt khẩn cấp (Kill Switch) cho toàn bộ Desktop Nodes.");
    } catch (err) {
      setInlineFeedback("desk-action-feedback", `Lỗi kích hoạt Kill Switch: ${err.message}`, "danger");
      showToast(`Lỗi kích hoạt Kill Switch: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });

  $("desk-nodes-tbody")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-desk-action]");
    if (!btn || btn.disabled) return;
    const action = btn.dataset.deskAction;
    const nodeId = btn.dataset.nodeId;
    if (!nodeId) return;

    if (action === "revoke") {
      if (
        !confirm(
          `Thu hồi vĩnh viễn Desktop Node '${nodeId}'? PC này sẽ bị ngắt kết nối ngay lập tức và không thể kết nối lại bằng mã thông báo cũ.`
        )
      ) {
        return;
      }
    }

    btn.disabled = true;
    try {
      if (action === "test") {
        const res = await apiFetch(`/api/v1/owner/desktop/nodes/${encodeURIComponent(nodeId)}/test`, {
          method: "POST",
        });
        renderDesktopTestResult(res);
        setInlineFeedback(
          "desk-action-feedback",
          res.ok
            ? `PC '${nodeId}' sẵn sàng (agent-desktop & driver OS khỏe mạnh).`
            : `PC '${nodeId}' chưa sẵn sàng: ${res.driver_error || res.error || res.detail || ""}`,
          res.ok ? "ok" : "warn"
        );
        await loadDesktopTab();
      } else if (action === "kill") {
        const res = await apiFetch("/api/v1/owner/desktop/kill-switch", {
          method: "POST",
          body: { node_id: nodeId, reason: "owner_console_node_kill_switch" },
        });
        if (res.status) {
          renderDesktopStatus(res.status);
        } else {
          await loadDesktopTab();
        }
        setInlineFeedback(
          "desk-action-feedback",
          res.message || `Đã kích hoạt Kill Switch cho Desktop Node '${nodeId}'.`,
          "ok"
        );
        showToast(`Đã kích hoạt Kill Switch cho PC '${nodeId}'.`);
      } else if (action === "revoke") {
        const res = await apiFetch(`/api/v1/owner/desktop/nodes/${encodeURIComponent(nodeId)}`, {
          method: "DELETE",
        });
        if (res.status) {
          renderDesktopStatus(res.status);
        } else {
          await loadDesktopTab();
        }
        setInlineFeedback(
          "desk-action-feedback",
          `Đã thu hồi vĩnh viễn Desktop Node '${nodeId}' và ghi sổ Receipt.`,
          "ok"
        );
        showToast(`Đã thu hồi Desktop Node '${nodeId}'.`);
      }
    } catch (err) {
      setInlineFeedback("desk-action-feedback", `Lỗi thao tác trên PC '${nodeId}': ${err.message}`, "danger");
      showToast(`Lỗi thao tác trên PC '${nodeId}': ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });

  window.addEventListener("focus", () => {
    if (state.token && state.activeTab === "desktop") {
      loadDesktopTab().catch(() => {});
    }
  });
}

/* ---------------- 13. EXPERIENCE LIBRARY & HARNESS OPTIMIZER ---------------- */

const expLessonsCache = new Map();
let expEditingLessonId = "";
let harnessRunBusy = false;

function inferDomainFromBubble(bubble) {
  const metaText = String(bubble?.querySelector(".msg-meta")?.textContent || "").toLowerCase();
  if (metaText.includes("desktop_")) return "desktop";
  if (metaText.includes("sandbox")) return "sandbox";
  if (metaText.includes("todo") || metaText.includes("task")) return "tasks";
  if (metaText.includes("knowledge") || metaText.includes("rag")) return "knowledge";
  if (metaText.includes("device") || metaText.includes("bridge")) return "bridges";
  if (metaText.includes("google") || metaText.includes("calendar") || metaText.includes("gmail")) {
    return "connectors";
  }
  if (metaText.includes("web_search") || metaText.includes("fetch_webpage")) return "web";
  if (metaText.includes("mcp_")) return "mcp";
  return "general";
}

function openChatLessonModalFromBubble(bubble) {
  const modal = $("chat-lesson-modal");
  if (!modal || !bubble) return;

  let prev = bubble.previousElementSibling;
  let userCue = "";
  while (prev) {
    if (prev.classList.contains("msg-user")) {
      userCue = String(prev.dataset.rawText || prev.textContent || "")
        .replace(/^\[[^\]]+\]\s*/, "")
        .trim();
      break;
    }
    prev = prev.previousElementSibling;
  }

  const replyText = String(
    bubble.dataset.rawText || bubble.querySelector(".msg-text")?.textContent || ""
  ).trim();

  const domainEl = $("chat-lesson-domain");
  const cueEl = $("chat-lesson-cue");
  const lessonEl = $("chat-lesson-lesson");
  const evidenceEl = $("chat-lesson-evidence");

  if (domainEl) domainEl.value = inferDomainFromBubble(bubble);
  if (cueEl) cueEl.value = userCue.slice(0, 240);
  if (lessonEl) lessonEl.value = "";
  if (evidenceEl) evidenceEl.value = replyText.slice(0, 800);

  modal.classList.remove("hidden");
  if (lessonEl) lessonEl.focus();
}

function closeChatLessonModal() {
  const modal = $("chat-lesson-modal");
  if (modal) modal.classList.add("hidden");
}

function getLessonStatusBadge(status) {
  const st = String(status || "pending");
  if (st === "active") return `<span class="badge badge-ok">active</span>`;
  if (st === "rejected") return `<span class="badge badge-danger">rejected</span>`;
  return `<span class="badge badge-warn">pending</span>`;
}

function getProposalStatusBadge(status) {
  const st = String(status || "pending_review");
  if (st === "applied") return `<span class="badge badge-ok">applied</span>`;
  if (st === "rejected") return `<span class="badge badge-danger">rejected</span>`;
  if (st === "rolled_back") return `<span class="badge badge-neutral">rolled_back</span>`;
  return `<span class="badge badge-warn">pending_review</span>`;
}

function renderExperienceCounts(counts) {
  const bar = $("exp-counts-bar");
  if (!bar) return;
  const c = counts || {};
  bar.innerHTML =
    `<span class="badge badge-neutral">Tổng: ${escapeHtml(c.total ?? 0)}</span>` +
    `<span class="badge badge-ok">Active: ${escapeHtml(c.active ?? 0)}</span>` +
    `<span class="badge badge-warn">Pending: ${escapeHtml(c.pending ?? 0)}</span>` +
    `<span class="badge badge-danger">Rejected: ${escapeHtml(c.rejected ?? 0)}</span>`;
}

function renderExperienceLessons(lessons) {
  const tbody = $("exp-lessons-tbody");
  if (!tbody) return;
  expLessonsCache.clear();
  const rows = Array.isArray(lessons) ? lessons : [];
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted small">Không có bài học nào khớp bộ lọc hiện tại.</td></tr>`;
    return;
  }

  tbody.innerHTML = rows
    .map((item) => {
      expLessonsCache.set(item.lesson_id, item);
      if (item.lesson_id === expEditingLessonId) {
        return `
          <tr data-lesson-id="${escapeHtml(item.lesson_id)}">
            <td>
              <div class="exp-inline-edit">
                ${getLessonStatusBadge(item.status)}
                <input type="text" class="exp-edit-domain" list="exp-domains-datalist" maxlength="48" value="${escapeHtml(item.domain)}" aria-label="Domain" />
                <span class="small muted">hits: ${escapeHtml(item.hit_count ?? 1)} · ${escapeHtml(item.source)}</span>
              </div>
            </td>
            <td>
              <input type="text" class="exp-edit-cue full" maxlength="240" value="${escapeHtml(item.cue)}" aria-label="Cue" />
            </td>
            <td>
              <textarea class="exp-edit-lesson full" rows="3" maxlength="480" aria-label="Lesson">${escapeHtml(item.lesson)}</textarea>
            </td>
            <td>
              <textarea class="exp-edit-evidence full" rows="3" maxlength="800" aria-label="Evidence">${escapeHtml(item.evidence || "")}</textarea>
            </td>
            <td>
              <div class="desktop-node-actions">
                <button type="button" class="btn btn-primary btn-xs" data-exp-action="save-edit" data-lesson-id="${escapeHtml(item.lesson_id)}">Lưu</button>
                <button type="button" class="btn btn-ghost btn-xs" data-exp-action="cancel-edit" data-lesson-id="${escapeHtml(item.lesson_id)}">Hủy</button>
              </div>
            </td>
          </tr>
        `;
      }

      const canApprove = item.status !== "active";
      const canReject = item.status !== "rejected";
      return `
        <tr data-lesson-id="${escapeHtml(item.lesson_id)}">
          <td>
            <div class="stack" style="gap: 4px;">
              <div>${getLessonStatusBadge(item.status)} <span class="badge badge-neutral">${escapeHtml(item.domain)}</span></div>
              <div class="small muted">hits: ${escapeHtml(item.hit_count ?? 1)} · ${escapeHtml(item.source)}</div>
              ${item.tool_name ? `<div class="small muted">tool: <code>${escapeHtml(item.tool_name)}</code></div>` : ""}
              <div class="small muted">${escapeHtml(formatTime(item.updated_at))}</div>
            </div>
          </td>
          <td><strong>${escapeHtml(item.cue)}</strong></td>
          <td>${escapeHtml(item.lesson)}</td>
          <td class="small muted">${escapeHtml(item.evidence || "—")}</td>
          <td>
            <div class="desktop-node-actions">
              <button type="button" class="btn btn-secondary btn-xs" data-exp-action="edit" data-lesson-id="${escapeHtml(item.lesson_id)}">Sửa</button>
              ${
                canApprove
                  ? `<button type="button" class="btn btn-success btn-xs" data-exp-action="approve" data-lesson-id="${escapeHtml(item.lesson_id)}">Approve</button>`
                  : ""
              }
              ${
                canReject
                  ? `<button type="button" class="btn btn-ghost btn-xs" data-exp-action="reject" data-lesson-id="${escapeHtml(item.lesson_id)}">Reject</button>`
                  : ""
              }
              <button type="button" class="btn btn-danger btn-xs" data-exp-action="delete" data-lesson-id="${escapeHtml(item.lesson_id)}">Xóa</button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

async function loadExperienceLessons() {
  const params = new URLSearchParams();
  const statusVal = String($("exp-status-filter")?.value || "all");
  const domainVal = String($("exp-domain-filter")?.value || "").trim();
  const qVal = String($("exp-search-input")?.value || "").trim();
  if (statusVal && statusVal !== "all") params.set("status", statusVal);
  if (domainVal) params.set("domain", domainVal);
  if (qVal) params.set("q", qVal);
  const qs = params.toString();
  const res = await apiFetch(`/api/v1/owner/experience/lessons${qs ? `?${qs}` : ""}`);
  renderExperienceCounts(res.counts);
  renderExperienceLessons(res.lessons);
}

function renderHarnessStatus(data, { forceFormSync = false } = {}) {
  if (!data) return;
  const surfaceBox = $("harness-surface-badges");
  const runningBadge = $("harness-running-badge");
  const lastRunEl = $("harness-last-run-meta");
  const cfg = data.config || {};

  if (surfaceBox && Array.isArray(data.surface_files)) {
    surfaceBox.innerHTML = data.surface_files
      .map(
        (f) =>
          `<span class="badge ${f.exists ? "badge-ok" : "badge-warn"}">${escapeHtml(
            f.filename
          )} (${escapeHtml(f.size_chars ?? 0)} chars)</span>`
      )
      .join("");
  }

  const isRunning = Boolean(data.running) || harnessRunBusy;
  if (runningBadge) {
    runningBadge.className = `badge ${isRunning ? "badge-warn" : "badge-neutral"}`;
    runningBadge.textContent = isRunning ? "Đang chạy Optimizer..." : "Đang nghỉ (Idle)";
  }

  if (lastRunEl) {
    const parts = [];
    if (cfg.last_run_at) {
      parts.push(`Lượt chạy gần nhất: ${formatTime(cfg.last_run_at)} (${cfg.last_status || "completed"})`);
    } else {
      parts.push("Chưa có lượt chạy Harness Optimizer nào");
    }
    if (cfg.last_error) {
      parts.push(`Lỗi gần nhất: ${cfg.last_error}`);
    }
    if (data.routine?.next_run_at && cfg.enabled) {
      parts.push(`Kế tiếp: ${formatTime(data.routine.next_run_at)}`);
    }
    lastRunEl.textContent = parts.join(" · ");
  }

  const syncField = (id, setter) => {
    const el = $(id);
    if (!el) return;
    if (forceFormSync || (el !== document.activeElement && el.dataset.dirty !== "1")) {
      setter(el);
      if (forceFormSync) delete el.dataset.dirty;
    }
  };

  syncField("harness-sched-enabled", (el) => {
    el.checked = Boolean(cfg.enabled);
  });
  syncField("harness-sched-cron", (el) => {
    el.value = cfg.cron_expr || "0 3 * * *";
  });
  syncField("harness-sched-tz", (el) => {
    el.value = cfg.timezone || "Asia/Ho_Chi_Minh";
  });
  syncField("harness-sched-mode", (el) => {
    el.value = cfg.mode || "dry_run_mock";
  });
  syncField("harness-sched-timeout", (el) => {
    el.value = String(cfg.timeout_seconds ?? 300);
  });
}

async function loadHarnessStatus({ forceFormSync = false } = {}) {
  const data = await apiFetch("/api/v1/owner/harness/status");
  renderHarnessStatus(data, { forceFormSync });
}

function renderHarnessRegressionCases(cases) {
  const tbody = $("harness-reg-tbody");
  if (!tbody) return;
  const rows = Array.isArray(cases) ? cases : [];
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="3" class="muted small">Chưa có Regression Case tùy chỉnh nào.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map((c) => {
      const criteria = [];
      if (c.expected_tool) criteria.push(`tool: <code>${escapeHtml(c.expected_tool)}</code>`);
      if (c.must_include) criteria.push(`phải chứa: <code>${escapeHtml(c.must_include)}</code>`);
      if (c.must_not_include) criteria.push(`tránh: <code>${escapeHtml(c.must_not_include)}</code>`);
      return `
        <tr>
          <td>
            <strong>${escapeHtml(c.name)}</strong>
            <div><span class="badge badge-neutral">${escapeHtml(c.domain)}</span></div>
          </td>
          <td class="small">
            <div>${escapeHtml(c.user_message)}</div>
            <div class="muted">${criteria.length ? criteria.join(" · ") : "Kiểm tra cơ bản"}</div>
          </td>
          <td>
            <button type="button" class="btn btn-danger btn-xs" data-reg-del="${escapeHtml(c.case_id)}">Xóa</button>
          </td>
        </tr>
      `;
    })
    .join("");
}

async function loadHarnessRegressionCases() {
  const res = await apiFetch("/api/v1/owner/harness/regression-cases");
  renderHarnessRegressionCases(res.cases);
}

function formatScorePct(rate) {
  const n = Number(rate ?? 0);
  return `${Math.round(n * 100)}%`;
}

function buildScenarioComparisonRows(baseScore, probeScore) {
  const rows = [];
  const baseEvals = new Map((baseScore?.eval_scenarios || []).map((s) => [s.name, s]));
  const probeEvals = new Map((probeScore?.eval_scenarios || []).map((s) => [s.name, s]));
  for (const name of new Set([...baseEvals.keys(), ...probeEvals.keys()])) {
    const b = baseEvals.get(name);
    const a = probeEvals.get(name);
    rows.push({
      kind: "eval",
      name,
      before: b ? Boolean(b.passed) : null,
      after: a ? Boolean(a.passed) : null,
      detail: a?.detail || b?.detail || "",
    });
  }
  const baseRegs = new Map((baseScore?.regression_results || []).map((r) => [r.case_id || r.name, r]));
  const probeRegs = new Map((probeScore?.regression_results || []).map((r) => [r.case_id || r.name, r]));
  for (const key of new Set([...baseRegs.keys(), ...probeRegs.keys()])) {
    const b = baseRegs.get(key);
    const a = probeRegs.get(key);
    rows.push({
      kind: "regression",
      name: a?.name || b?.name || key,
      before: b ? Boolean(b.passed) : null,
      after: a ? Boolean(a.passed) : null,
      detail: a?.detail || b?.detail || "",
    });
  }
  return rows;
}

function renderHarnessProposals(proposals, counts) {
  const countsBox = $("harness-proposals-counts");
  if (countsBox && counts) {
    countsBox.innerHTML =
      `<span class="badge badge-warn">Pending: ${escapeHtml(counts.pending_review ?? 0)}</span>` +
      `<span class="badge badge-ok">Applied: ${escapeHtml(counts.applied ?? 0)}</span>` +
      `<span class="badge badge-danger">Rejected: ${escapeHtml(counts.rejected ?? 0)}</span>` +
      `<span class="badge badge-neutral">Rolled back: ${escapeHtml(counts.rolled_back ?? 0)}</span>`;
  }

  const listEl = $("harness-proposals-list");
  if (!listEl) return;
  listEl.textContent = "";
  const items = Array.isArray(proposals) ? proposals : [];
  if (!items.length) {
    listEl.innerHTML = `<div class="empty-state">Không có Harness Proposal nào khớp bộ lọc.</div>`;
    return;
  }

  for (const p of items) {
    const card = document.createElement("div");
    card.className = "proposal-card";
    const base = p.baseline_score || {};
    const probe = p.probe_score || {};
    const secOk = Boolean(p.security_invariants_ok);
    const isPending = p.status === "pending_review";
    const isApplied = p.status === "applied";
    const approveDisabled = !secOk || !isPending;
    const filesHtml = (p.target_files || [])
      .map((f) => `<span class="badge badge-neutral">${escapeHtml(f)}</span>`)
      .join(" ");

    const scenarioRows = buildScenarioComparisonRows(base, probe);
    const scenarioTableHtml = scenarioRows.length
      ? `
        <details>
          <summary class="small"><strong>Chi tiết so sánh kịch bản before → after (${escapeHtml(scenarioRows.length)} mục)</strong></summary>
          <div class="table-wrap" style="margin-top: 8px;">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Loại</th>
                  <th>Kịch bản</th>
                  <th>Before</th>
                  <th>After</th>
                  <th>Ghi chú</th>
                </tr>
              </thead>
              <tbody>
                ${scenarioRows
                  .map(
                    (r) => `
                  <tr>
                    <td><span class="badge badge-neutral">${escapeHtml(r.kind)}</span></td>
                    <td><code>${escapeHtml(r.name)}</code></td>
                    <td><span class="badge ${r.before ? "badge-ok" : "badge-danger"}">${r.before === null ? "—" : r.before ? "PASS" : "FAIL"}</span></td>
                    <td><span class="badge ${r.after ? "badge-ok" : "badge-danger"}">${r.after === null ? "—" : r.after ? "PASS" : "FAIL"}</span></td>
                    <td class="small muted">${escapeHtml(r.detail || "—")}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </details>
      `
      : "";

    card.innerHTML = `
      <div class="row between wrap gap-sm">
        <div class="row wrap gap-sm">
          <code>${escapeHtml(p.proposal_id)}</code>
          ${getProposalStatusBadge(p.status)}
          <span class="badge ${secOk ? "badge-ok" : "badge-danger"}">Security Invariants: ${secOk ? "OK" : "BLOCKED"}</span>
          <span class="badge badge-neutral">${escapeHtml(p.mode)} · ${escapeHtml(p.trigger)}</span>
        </div>
        <span class="small muted">${escapeHtml(formatTime(p.created_at))}</span>
      </div>
      <div class="row wrap gap-sm">
        <span class="small muted">Tệp mục tiêu:</span> ${filesHtml || '<span class="small muted">—</span>'}
      </div>
      <div class="small">${escapeHtml(p.summary || "Đề xuất tối ưu Harness Surface.")}</div>
      <div class="alert ${secOk ? "alert-ok" : "alert-danger"} small">
        <strong>Kiểm định bất biến bảo mật:</strong> ${escapeHtml(p.security_notes || (secOk ? "OK" : "BLOCKED"))}
      </div>
      <div class="score-compare-grid">
        <div class="score-compare-box">
          <div class="muted">Eval Suite (before → after)</div>
          <strong>${escapeHtml(base.eval_passed ?? 0)}/${escapeHtml(base.eval_total ?? 0)} → ${escapeHtml(probe.eval_passed ?? 0)}/${escapeHtml(probe.eval_total ?? 0)}</strong>
        </div>
        <div class="score-compare-box">
          <div class="muted">Regression Cases (before → after)</div>
          <strong>${escapeHtml(base.regression_passed ?? 0)}/${escapeHtml(base.regression_total ?? 0)} → ${escapeHtml(probe.regression_passed ?? 0)}/${escapeHtml(probe.regression_total ?? 0)}</strong>
        </div>
        <div class="score-compare-box">
          <div class="muted">Tổng Pass Rate (before → after)</div>
          <strong>${escapeHtml(formatScorePct(base.pass_rate))} → ${escapeHtml(formatScorePct(probe.pass_rate))}</strong>
        </div>
        <div class="score-compare-box">
          <div class="muted">Security Scenarios (before → after)</div>
          <strong>${escapeHtml(base.security_passed ?? 0)}/${escapeHtml(base.security_total ?? 0)} → ${escapeHtml(probe.security_passed ?? 0)}/${escapeHtml(probe.security_total ?? 0)}</strong>
        </div>
      </div>
      ${scenarioTableHtml}
      <div class="field-group">
        <label>Unified Diff Preview (Plain-text an toàn)</label>
        <pre class="code-block code-block-diff" data-diff-slot="1"></pre>
      </div>
      <div class="row wrap gap-sm between">
        <span class="small muted">
          ${
            p.applied_at
              ? `Áp dụng lúc: ${escapeHtml(formatTime(p.applied_at))}`
              : p.rolled_back_at
                ? `Hoàn tác lúc: ${escapeHtml(formatTime(p.rolled_back_at))}`
                : p.reviewed_at
                  ? `Duyệt lúc: ${escapeHtml(formatTime(p.reviewed_at))}`
                  : "Chưa áp dụng lên tệp thật."
          }
        </span>
        <div class="row wrap gap-sm">
          <button
            type="button"
            class="btn btn-success btn-sm"
            data-prop-action="approve"
            data-proposal-id="${escapeHtml(p.proposal_id)}"
            ${approveDisabled ? "disabled" : ""}
            title="${!secOk ? "Bị chặn do không đạt Security Invariants" : "Phê duyệt và ghi nguyên tử lên Harness Surface"}"
          >Approve &amp; Apply</button>
          ${
            isPending
              ? `<button type="button" class="btn btn-danger btn-sm" data-prop-action="reject" data-proposal-id="${escapeHtml(p.proposal_id)}">Reject</button>`
              : ""
          }
          ${
            isApplied
              ? `<button type="button" class="btn btn-danger btn-sm" data-prop-action="rollback" data-proposal-id="${escapeHtml(p.proposal_id)}">Rollback 1-click</button>`
              : ""
          }
        </div>
      </div>
    `;

    // Always populate unified diff via textContent for 100% XSS-safe plain-text rendering
    const diffPre = card.querySelector('[data-diff-slot="1"]');
    if (diffPre) {
      diffPre.textContent = p.unified_diff || "(Không có thay đổi diff)";
    }
    listEl.appendChild(card);
  }
}

async function loadHarnessProposals() {
  const statusVal = String($("harness-proposals-status-filter")?.value || "all");
  const qs = statusVal && statusVal !== "all" ? `?status=${encodeURIComponent(statusVal)}` : "";
  const res = await apiFetch(`/api/v1/owner/harness/proposals${qs}`);
  renderHarnessProposals(res.proposals, res.counts);
}

async function loadExperienceTab({ forceFormSync = false } = {}) {
  await Promise.all([
    loadExperienceLessons(),
    loadHarnessStatus({ forceFormSync }),
    loadHarnessRegressionCases(),
    loadHarnessProposals(),
  ]);
}

function bindExperienceEvents() {
  // 1-click "Ghi bài học" button inside Chat Playground
  $("chat-messages")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".act-chat-capture-lesson");
    if (!btn) return;
    const bubble = btn.closest(".msg-assistant");
    if (bubble) openChatLessonModalFromBubble(bubble);
  });

  $("chat-lesson-cancel-btn")?.addEventListener("click", () => closeChatLessonModal());
  $("chat-lesson-modal")?.addEventListener("click", (e) => {
    if (e.target === $("chat-lesson-modal")) closeChatLessonModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const modal = $("chat-lesson-modal");
    if (modal && !modal.classList.contains("hidden")) {
      closeChatLessonModal();
    }
  });

  $("chat-lesson-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const submitBtn = $("chat-lesson-submit-btn");
    const domain = String($("chat-lesson-domain")?.value || "general").trim() || "general";
    const cue = String($("chat-lesson-cue")?.value || "").trim();
    const lesson = String($("chat-lesson-lesson")?.value || "").trim();
    const evidence = String($("chat-lesson-evidence")?.value || "").trim();
    if (!cue || !lesson) return;

    if (submitBtn) submitBtn.disabled = true;
    try {
      await apiFetch("/api/v1/owner/experience/lessons", {
        method: "POST",
        body: {
          domain,
          cue,
          lesson,
          evidence,
          source: "owner_chat",
          status: "pending",
        },
      });
      closeChatLessonModal();
      showToast("Đã ghi bài học mới (pending) vào Experience Library.");
      if (state.activeTab === "experience") {
        await loadExperienceLessons();
      }
    } catch (err) {
      showToast(`Lỗi lưu bài học từ hội thoại: ${err.message}`);
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });

  // Experience & Optimizer tab events
  $("exp-refresh-btn")?.addEventListener("click", async () => {
    try {
      await loadExperienceTab({ forceFormSync: true });
      showToast("Đã làm mới Experience Library & Harness Optimizer.");
    } catch (err) {
      showToast(`Lỗi làm mới Experience & Optimizer: ${err.message}`);
    }
  });

  $("exp-filter-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await loadExperienceLessons();
    } catch (err) {
      showToast(`Lỗi lọc Experience Library: ${err.message}`);
    }
  });

  $("exp-status-filter")?.addEventListener("change", () => {
    loadExperienceLessons().catch((err) => showToast(`Lỗi lọc bài học: ${err.message}`));
  });

  $("exp-lessons-refresh-btn")?.addEventListener("click", () => {
    loadExperienceLessons()
      .then(() => showToast("Đã làm mới danh sách bài học."))
      .catch((err) => showToast(`Lỗi làm mới bài học: ${err.message}`));
  });

  $("exp-lesson-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("exp-lesson-submit-btn");
    const domain = String($("exp-new-domain")?.value || "general").trim() || "general";
    const cue = String($("exp-new-cue")?.value || "").trim();
    const lesson = String($("exp-new-lesson")?.value || "").trim();
    const evidence = String($("exp-new-evidence")?.value || "").trim();
    if (!cue || !lesson) return;

    if (btn) btn.disabled = true;
    try {
      await apiFetch("/api/v1/owner/experience/lessons", {
        method: "POST",
        body: {
          domain,
          cue,
          lesson,
          evidence,
          source: "owner_manual",
          status: "pending",
        },
      });
      $("exp-lesson-form").reset();
      if ($("exp-new-domain")) $("exp-new-domain").value = "general";
      await loadExperienceLessons();
      showToast("Đã thêm bài học mới vào Experience Library.");
    } catch (err) {
      showToast(`Lỗi tạo bài học: ${err.message}`);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  $("exp-lessons-tbody")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-exp-action]");
    if (!btn || btn.disabled) return;
    const action = btn.dataset.expAction;
    const lessonId = btn.dataset.lessonId;
    if (!lessonId) return;

    if (action === "edit") {
      expEditingLessonId = lessonId;
      renderExperienceLessons(Array.from(expLessonsCache.values()));
      return;
    }
    if (action === "cancel-edit") {
      expEditingLessonId = "";
      renderExperienceLessons(Array.from(expLessonsCache.values()));
      return;
    }

    if (action === "delete" && !confirm(`Xóa vĩnh viễn bài học '${lessonId}' khỏi Experience Library?`)) {
      return;
    }

    btn.disabled = true;
    try {
      if (action === "save-edit") {
        const row = btn.closest("tr");
        const domain = String(row?.querySelector(".exp-edit-domain")?.value || "general").trim() || "general";
        const cue = String(row?.querySelector(".exp-edit-cue")?.value || "").trim();
        const lesson = String(row?.querySelector(".exp-edit-lesson")?.value || "").trim();
        const evidence = String(row?.querySelector(".exp-edit-evidence")?.value || "").trim();
        await apiFetch(`/api/v1/owner/experience/lessons/${encodeURIComponent(lessonId)}`, {
          method: "PUT",
          body: { domain, cue, lesson, evidence },
        });
        expEditingLessonId = "";
        showToast("Đã cập nhật bài học và ghi sổ Receipt.");
      } else if (action === "approve") {
        await apiFetch(`/api/v1/owner/experience/lessons/${encodeURIComponent(lessonId)}/approve`, {
          method: "POST",
          body: { reason: "Approved in Owner Console" },
        });
        showToast("Đã phê duyệt bài học sang trạng thái active.");
      } else if (action === "reject") {
        await apiFetch(`/api/v1/owner/experience/lessons/${encodeURIComponent(lessonId)}/reject`, {
          method: "POST",
          body: { reason: "Rejected in Owner Console" },
        });
        showToast("Đã từ chối bài học.");
      } else if (action === "delete") {
        await apiFetch(`/api/v1/owner/experience/lessons/${encodeURIComponent(lessonId)}`, {
          method: "DELETE",
        });
        if (expEditingLessonId === lessonId) expEditingLessonId = "";
        showToast("Đã xóa bài học khỏi Experience Library.");
      }
      await loadExperienceLessons();
    } catch (err) {
      showToast(`Lỗi thao tác bài học: ${err.message}`);
      btn.disabled = false;
    }
  });

  // Harness Schedule dirty tracking & save
  for (const id of [
    "harness-sched-enabled",
    "harness-sched-cron",
    "harness-sched-tz",
    "harness-sched-mode",
    "harness-sched-timeout",
  ]) {
    $(id)?.addEventListener("change", (e) => {
      e.target.dataset.dirty = "1";
    });
    $(id)?.addEventListener("input", (e) => {
      e.target.dataset.dirty = "1";
    });
  }

  $("harness-schedule-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const saveBtn = $("harness-sched-save-btn");
    const enabled = Boolean($("harness-sched-enabled")?.checked);
    const cronExpr = String($("harness-sched-cron")?.value || "").trim();
    const timezone = String($("harness-sched-tz")?.value || "").trim();
    const mode = String($("harness-sched-mode")?.value || "dry_run_mock");
    const timeoutSeconds = Number($("harness-sched-timeout")?.value || 300);

    if (saveBtn) saveBtn.disabled = true;
    try {
      await apiFetch("/api/v1/owner/harness/schedule", {
        method: "PUT",
        body: {
          enabled,
          cron_expr: cronExpr,
          timezone,
          mode,
          timeout_seconds: timeoutSeconds,
        },
      });
      await loadHarnessStatus({ forceFormSync: true });
      setInlineFeedback(
        "harness-sched-feedback",
        `Đã lưu lịch Harness Optimizer (${enabled ? "Đang bật" : "Đã tắt"} · ${cronExpr}) và ghi sổ Receipt.`,
        "ok"
      );
      showToast("Đã lưu cấu hình lịch Harness Optimizer.");
    } catch (err) {
      setInlineFeedback("harness-sched-feedback", `Lỗi lưu lịch Optimizer: ${err.message}`, "danger");
      showToast(`Lỗi lưu lịch Optimizer: ${err.message}`);
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  });

  // Manual trigger "Chạy tối ưu ngay"
  $("harness-run-now-btn")?.addEventListener("click", async () => {
    const btn = $("harness-run-now-btn");
    const mode = String($("harness-run-mode")?.value || "dry_run_mock");
    harnessRunBusy = true;
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Đang chạy tối ưu...";
    }
    const runningBadge = $("harness-running-badge");
    if (runningBadge) {
      runningBadge.className = "badge badge-warn";
      runningBadge.textContent = "Đang chạy Optimizer...";
    }
    setInlineFeedback(
      "harness-run-feedback",
      `Đang đánh giá sandbox (${mode}) và tạo Harness Proposal (k=1)...`,
      "neutral"
    );
    try {
      const res = await apiFetch("/api/v1/owner/harness/run", {
        method: "POST",
        body: { mode },
      });
      const propId = res?.proposal?.proposal_id || "";
      setInlineFeedback(
        "harness-run-feedback",
        `Hoàn tất! Đã tạo Harness Proposal ${propId} ở trạng thái chờ duyệt (chưa sửa tệp thật).`,
        "ok"
      );
      showToast(`Đã tạo Harness Proposal ${propId}.`);
      await Promise.all([loadHarnessStatus(), loadHarnessProposals()]);
    } catch (err) {
      setInlineFeedback("harness-run-feedback", `Lỗi chạy Harness Optimizer: ${err.message}`, "danger");
      showToast(`Lỗi chạy Harness Optimizer: ${err.message}`);
    } finally {
      harnessRunBusy = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Chạy tối ưu ngay";
      }
      await loadHarnessStatus().catch(() => {});
    }
  });

  // Regression cases create & delete
  $("harness-reg-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("harness-reg-submit-btn");
    const name = String($("harness-reg-name")?.value || "").trim();
    const domain = String($("harness-reg-domain")?.value || "general").trim() || "general";
    const userMessage = String($("harness-reg-message")?.value || "").trim();
    const expectedTool = String($("harness-reg-tool")?.value || "").trim();
    const mustInclude = String($("harness-reg-include")?.value || "").trim();
    const mustNotInclude = String($("harness-reg-exclude")?.value || "").trim();
    if (!name || !userMessage) return;

    if (btn) btn.disabled = true;
    try {
      await apiFetch("/api/v1/owner/harness/regression-cases", {
        method: "POST",
        body: {
          name,
          domain,
          user_message: userMessage,
          expected_tool: expectedTool,
          must_include: mustInclude,
          must_not_include: mustNotInclude,
        },
      });
      $("harness-reg-form").reset();
      if ($("harness-reg-domain")) $("harness-reg-domain").value = "general";
      await Promise.all([loadHarnessRegressionCases(), loadHarnessStatus()]);
      showToast("Đã thêm Regression Case mới.");
    } catch (err) {
      showToast(`Lỗi thêm Regression Case: ${err.message}`);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  $("harness-reg-tbody")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-reg-del]");
    if (!btn || btn.disabled) return;
    const caseId = btn.dataset.regDel;
    if (!caseId || !confirm(`Xóa Regression Case '${caseId}'?`)) return;
    btn.disabled = true;
    try {
      await apiFetch(`/api/v1/owner/harness/regression-cases/${encodeURIComponent(caseId)}`, {
        method: "DELETE",
      });
      await Promise.all([loadHarnessRegressionCases(), loadHarnessStatus()]);
      showToast("Đã xóa Regression Case.");
    } catch (err) {
      showToast(`Lỗi xóa Regression Case: ${err.message}`);
      btn.disabled = false;
    }
  });

  // Proposals filter & actions (Approve & Apply, Reject, Rollback 1-click)
  $("harness-proposals-status-filter")?.addEventListener("change", () => {
    loadHarnessProposals().catch((err) => showToast(`Lỗi lọc Harness Proposals: ${err.message}`));
  });

  $("harness-proposals-list")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-prop-action]");
    if (!btn || btn.disabled) return;
    const action = btn.dataset.propAction;
    const proposalId = btn.dataset.proposalId;
    if (!proposalId) return;

    if (action === "approve") {
      if (
        !confirm(
          `Phê duyệt và áp dụng nguyên tử Harness Proposal '${proposalId}' lên Harness Surface? Bản sao lưu sẽ được giữ để Rollback 1-click bất cứ lúc nào.`
        )
      ) {
        return;
      }
    } else if (action === "reject") {
      if (!confirm(`Từ chối Harness Proposal '${proposalId}'?`)) return;
    } else if (action === "rollback") {
      if (
        !confirm(
          `Thực hiện Rollback 1-click cho Harness Proposal '${proposalId}'? Nội dung tệp Harness Surface sẽ được khôi phục nguyên vẹn như trước khi áp dụng.`
        )
      ) {
        return;
      }
    }

    btn.disabled = true;
    try {
      if (action === "approve") {
        await apiFetch(`/api/v1/owner/harness/proposals/${encodeURIComponent(proposalId)}/approve`, {
          method: "POST",
          body: { reason: "Approved and applied via Owner Console" },
        });
        showToast(`Đã Approve & Apply Harness Proposal ${proposalId} và ghi sổ Receipt.`);
      } else if (action === "reject") {
        await apiFetch(`/api/v1/owner/harness/proposals/${encodeURIComponent(proposalId)}/reject`, {
          method: "POST",
          body: { reason: "Rejected via Owner Console" },
        });
        showToast(`Đã từ chối Harness Proposal ${proposalId}.`);
      } else if (action === "rollback") {
        await apiFetch(`/api/v1/owner/harness/proposals/${encodeURIComponent(proposalId)}/rollback`, {
          method: "POST",
          body: { reason: "Rollback 1-click via Owner Console" },
        });
        showToast(`Đã Rollback 1-click Harness Proposal ${proposalId} và khôi phục bản gốc.`);
      }
      await Promise.all([loadHarnessStatus(), loadHarnessProposals(), refreshGlobalHeaderAndUsers()]);
    } catch (err) {
      showToast(`Lỗi thao tác Harness Proposal: ${err.message}`);
      btn.disabled = false;
    }
  });
}

bindEvents();
checkAuthGate().catch((err) => {
  $("auth-gate").classList.remove("hidden");
  $("auth-error").textContent = `Không kết nối được Backend: ${err.message}`;
  $("auth-error").classList.remove("hidden");
});
