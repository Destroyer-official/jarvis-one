const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

const SESSION_KEY = "jarvis.session_id";
const TOKEN_KEY = "jarvis.gateway_token";

function ensureSessionId() {
  let id = localStorage.getItem(SESSION_KEY);
  if (!id) {
    id = "web-" + Math.random().toString(36).slice(2, 10);
    localStorage.setItem(SESSION_KEY, id);
  }
  return id;
}

const state = {
  sessionId: ensureSessionId(),
  backends: [],
  routing: null,
  loadedBackends: [],
  busy: false,
  activeRunId: null,
  pendingApprovalRunId: null,
  pendingBubble: null,
  liveSteps: [],
  activityFilter: "all",
  lastActivity: { runs: [], whatsapp: [] },
  eventsWs: null,
  mediaRecorder: null,
  recordingChunks: [],
  alertDismissed: false,
};

function showAuthBanner() {
  const banner = $("#auth-banner");
  if (banner) banner.classList.remove("hidden");
  const input = $("#token-input");
  if (input) input.focus();
}

function hideAuthBanner() {
  const banner = $("#auth-banner");
  if (banner) banner.classList.add("hidden");
}

async function api(path, options = {}) {
  const { headers: extraHeaders, ...rest } = options;
  const headers = { "Content-Type": "application/json", ...(extraHeaders || {}) };
  const tok = localStorage.getItem(TOKEN_KEY);
  if (tok && !headers.Authorization) headers.Authorization = `Bearer ${tok}`;
  const response = await fetch(path, { headers, ...rest });

  if (response.status === 401) {
    showAuthBanner();
  }

  let payload = null;
  const type = response.headers.get("content-type") || "";
  if (type.includes("application/json")) {
    payload = await response.json();
  } else {
    payload = await response.text();
  }
  if (!response.ok) {
    const detail = payload && typeof payload === "object" ? payload.detail : payload;
    throw new Error(detail || `HTTP ${response.status}`);
  }
  hideAuthBanner();
  return payload;
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(0, 19).replace("T", " ");
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function setHeaderChips(chips) {
  const container = $("#health-chips");
  if (!container) return;
  container.replaceChildren();
  for (const item of chips) {
    container.append(node("span", `chip ${item.tone || ""}`.trim(), item.text));
  }
}

function setLiveStatus(text) {
  const el = $("#live-status-text");
  if (el) el.textContent = text;
}

function roleTagForBackend(name) {
  const n = String(name || "").toLowerCase();
  if (n.includes("fast")) return "fast 1b";
  if (n.includes("lfm")) return "talk 1.7b";
  if (n.includes("think")) return "reason 2b";
  if (n.includes("brain")) return "plan 4b";
  if (n.includes("coder")) return "code 2b";
  if (n.includes("local")) return "chat 4b";
  if (n.includes("ollama")) return "ollama";
  return "";
}

// ── Markdown / Rich Safe Text Renderer ────────────────────────────────────────

function appendInlineFormatted(parent, text) {
  const parts = String(text || "").split(/(`[^`]+`|\*\*[^*]+\*\*|https?:\/\/[^\s)]+)/g);
  for (const part of parts) {
    if (!part) continue;
    if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
      parent.append(node("code", "", part.slice(1, -1)));
    } else if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
      const strong = node("strong", "", part.slice(2, -2));
      parent.append(strong);
    } else if (/^https?:\/\//.test(part)) {
      const a = node("a", "", part);
      a.href = part;
      a.target = "_blank";
      a.rel = "noreferrer";
      parent.append(a);
    } else {
      parent.append(document.createTextNode(part));
    }
  }
}

function buildRichContent(text) {
  const container = node("div", "content");
  const raw = String(text || "");
  const fenceRegex = /```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g;
  let lastIndex = 0;
  let match;

  const pushPlainBlock = (chunk) => {
    const lines = chunk.split(/\r?\n/);
    let listEl = null;
    for (const line of lines) {
      const bullet = line.match(/^\s*[-*]\s+(.+)$/);
      if (bullet) {
        if (!listEl) listEl = node("ul");
        const li = node("li");
        appendInlineFormatted(li, bullet[1]);
        listEl.append(li);
      } else {
        if (listEl) {
          container.append(listEl);
          listEl = null;
        }
        if (line.trim()) {
          const p = node("p");
          appendInlineFormatted(p, line);
          container.append(p);
        }
      }
    }
    if (listEl) container.append(listEl);
  };

  while ((match = fenceRegex.exec(raw)) !== null) {
    if (match.index > lastIndex) {
      pushPlainBlock(raw.slice(lastIndex, match.index));
    }
    const lang = match[1] || "text";
    const code = match[2].replace(/\n$/, "");
    const card = node("div", "code-card");
    const head = node("div", "code-head");
    head.append(node("span", "", lang));
    const copyBtn = node("button", "ghost", "Copy");
    copyBtn.type = "button";
    copyBtn.addEventListener("click", () => {
      navigator.clipboard?.writeText(code).catch(() => {});
      copyBtn.textContent = "Copied";
      setTimeout(() => { copyBtn.textContent = "Copy"; }, 1200);
    });
    head.append(copyBtn);
    card.append(head);
    const pre = node("pre");
    pre.textContent = code;
    card.append(pre);
    container.append(card);
    lastIndex = fenceRegex.lastIndex;
  }
  if (lastIndex < raw.length) {
    pushPlainBlock(raw.slice(lastIndex));
  }
  if (!container.childNodes.length) {
    container.append(node("p", "", raw || "(empty response)"));
  }
  return container;
}

// ── Models ────────────────────────────────────────────────────────────────────

function renderBackends() {
  const list = $("#backend-list");
  const select = $("#backend-select");
  list.replaceChildren();

  const previous = select.value || "";
  select.replaceChildren(new Option("Auto Smart Cascade (Recommended)", ""));

  if (!state.backends.length) {
    list.append(node("li", "muted", "No backends configured."));
    return;
  }

  const sortedBackends = [...state.backends].sort((a, b) => {
    const aLoaded = (a.loaded || state.loadedBackends.includes(a.name)) ? 2 : (a.available ? 1 : 0);
    const bLoaded = (b.loaded || state.loadedBackends.includes(b.name)) ? 2 : (b.available ? 1 : 0);
    if (aLoaded !== bLoaded) return bLoaded - aLoaded;
    return String(a.name || "").localeCompare(String(b.name || ""));
  });

  for (const backend of sortedBackends) {
    const option = new Option(
      `${backend.name}${backend.available ? "" : " — offline"}`,
      backend.name,
    );
    select.append(option);

    const item = node("li", `backend${previous === backend.name ? " pinned" : ""}`);
    item.title = "Click to pin/unpin this backend";
    item.addEventListener("click", () => {
      select.value = select.value === backend.name ? "" : backend.name;
      renderBackends();
      renderRouting();
    });

    const top = node("div", "backend-top");
    const name = node("span", "backend-name");
    name.append(node("span", `dot ${backend.available ? "up" : ""}`.trim()));
    name.append(node("span", "", backend.name));
    top.append(name);

    const tags = node("div", "backend-tags");
    const roleTag = roleTagForBackend(backend.name);
    if (roleTag) tags.append(node("span", "badge role", roleTag));
    const isLoaded = backend.loaded || state.loadedBackends.includes(backend.name);
    if (isLoaded) tags.append(node("span", "badge hot", "resident"));
    else tags.append(node("span", "badge", backend.available ? "ready" : "offline"));
    top.append(tags);
    item.append(top);

    const bits = [];
    if (backend.kind) bits.push(backend.kind);
    if (!backend.available && backend.reason) {
      bits.push(String(backend.reason).split("(")[0].replace(/[A-Z]:\\[^\s]+/gi, "local path").trim());
    } else if (backend.model) {
      bits.push(backend.model);
    }
    if (bits.length) item.append(node("div", "backend-meta", bits.join(" · ")));
    list.append(item);
  }

  const selected = select.value || previous || "";
  select.value = [...select.options].some((option) => option.value === selected) ? selected : "";
}

function renderRouting() {
  const routing = state.routing;
  const hint = $("#routing-hint");
  const selected = $("#backend-select").value;

  if (selected) {
    const backend = state.backends.find((entry) => entry.name === selected);
    if (backend) {
      hint.textContent = backend.available
        ? `Pinned to ${backend.name}${backend.model ? ` (${backend.model})` : ""}.`
        : `Pinned to ${backend.name}, currently offline: ${backend.reason || "unavailable"}.`;
      return;
    }
  }

  if (!routing) {
    hint.textContent = "Routing information unavailable.";
    return;
  }
  const ready = Array.isArray(routing.available)
    ? routing.available.length
    : state.backends.filter((b) => b.available).length;
  hint.textContent = `${ready}/${state.backends.length} ready · smart cascade active`;
}

async function loadModels() {
  try {
    const result = await api("/api/models/backends");
    state.backends = result.backends || [];
    state.routing = {
      ...(result.routing || {}),
      default: result.default,
      available: result.available,
    };
    renderBackends();
    renderRouting();
  } catch (error) {
    $("#backend-list").replaceChildren(
      node("li", "muted", `Could not load backends: ${error.message}`),
    );
    $("#routing-hint").textContent = "Model router unavailable.";
  }
}

// ── Memory Explorer ───────────────────────────────────────────────────────────

async function searchMemory(event) {
  if (event) event.preventDefault();
  const q = ($("#memory-query")?.value || "").trim();
  const box = $("#memory-results");
  if (!box) return;
  if (!q) {
    box.replaceChildren(node("li", "muted", "Enter a keyword to search JARVIS memory."));
    return;
  }
  box.replaceChildren(node("li", "muted", "Searching semantic & episodic tiers…"));
  try {
    const res = await api("/api/memory/recall", {
      method: "POST",
      body: JSON.stringify({ session_id: state.sessionId, query: q, top_k: 6 }),
    });
    const items = Array.isArray(res.results) ? res.results : [];
    box.replaceChildren();
    if (!items.length) {
      box.append(node("li", "muted", "No matching memories found."));
      return;
    }
    for (const item of items) {
      const li = node("li", "memory-item");
      const scoreTxt = typeof item.score === "number" ? ` · score ${item.score.toFixed(2)}` : "";
      li.append(node("div", "mem-meta", `${item.tier || "memory"}${scoreTxt}`));
      li.append(node("div", "mem-text", item.summary || item.content || JSON.stringify(item)));
      box.append(li);
    }
  } catch (err) {
    box.replaceChildren(node("li", "muted", `Memory recall error: ${err.message}`));
  }
}

// ── Runtime, Telemetry & Plugins ──────────────────────────────────────────────

function setRuntime(id, text, tone) {
  const element = document.getElementById(id);
  if (!element) return;
  element.textContent = text;
  element.className = tone || "";
}

function setMeter(valId, barId, pct, labelText) {
  const v = document.getElementById(valId);
  const b = document.getElementById(barId);
  if (v) v.textContent = labelText;
  if (b) {
    const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    b.style.width = `${clamped}%`;
  }
}

function updateAlertBanner(health) {
  const alertEl = $("#runtime-alert");
  const alertText = $("#runtime-alert-text");
  if (!alertEl || !alertText || state.alertDismissed || !health) return;
  const warnings = [];
  if (health.windows_session === 0) {
    warnings.push("Gateway is running in Windows Session 0 (service mode), which disables GPU Vulkan offload & desktop app control. Run Stop-Service JARVISOneGateway (Admin) then scripts/dev/start-jarvis.ps1.");
  } else if (health.gpu_offload_supported === false) {
    warnings.push("GPU offload inactive — running on CPU fallback.");
  }
  if (warnings.length) {
    alertText.textContent = warnings.join(" ");
    alertEl.classList.remove("hidden");
  } else {
    alertEl.classList.add("hidden");
  }
}

async function loadRuntime() {
  const results = await Promise.allSettled([
    api("/api/health"),
    api("/api/status"),
    api("/api/plugins"),
    api("/api/automation/status"),
    api("/api/security/status", { method: "POST", body: "{}" }),
    api("/api/system/info"),
    api("/api/schedules"),
    api("/api/mcp/servers"),
  ]);

  const health = results[0].status === "fulfilled" ? results[0].value : null;
  const status = results[1].status === "fulfilled" ? results[1].value : null;
  const plugins = results[2].status === "fulfilled" ? results[2].value : [];
  const automation = results[3].status === "fulfilled" ? results[3].value : null;
  const security = results[4].status === "fulfilled" ? results[4].value : null;
  const sysInfo = results[5].status === "fulfilled" ? results[5].value : null;
  const schedules = results[6].status === "fulfilled" ? results[6].value : null;
  const mcpData = results[7].status === "fulfilled" ? results[7].value : null;

  if (health) {
    state.loadedBackends = Array.isArray(health.loaded_backends) ? health.loaded_backends : [];
    const memory = health.memory || {};
    const tiers = ["working", "episodic_sqlite", "semantic_sqlite", "archival_vector", "graph"];
    const up = tiers.filter((tier) => memory[tier] === true || memory[tier] === "ok").length;

    const gpuText = health.gpu_offload_supported
      ? (health.windows_session === 0 ? "Session 0 (GPU blocked)" : "Vulkan GPU ready")
      : "CPU mode";
    const gpuTone = health.gpu_offload_supported && health.windows_session !== 0 ? "ok" : "warn";

    setHeaderChips([
      { text: `gateway ok · ${health.modules} modules`, tone: "ok" },
      { text: gpuText, tone: gpuTone },
      { text: `memory ${up}/${tiers.length}`, tone: up === tiers.length ? "ok" : "warn" },
      { text: `${health.proactive_plugins || 0} proactive`, tone: "ok" },
    ]);

    setRuntime("rt-gateway", "online", "ok");
    setRuntime("rt-gpu", gpuText, gpuTone);
    setRuntime("rt-kernel", `${health.modules} modules`, "ok");
    setRuntime("rt-memory", `${up}/${tiers.length} tiers${memory.rerank?.available ? " · rerank" : ""}`, up === tiers.length ? "ok" : "warn");
    const badge = $("#mem-tier-badge");
    if (badge) badge.textContent = `${up}/${tiers.length} tiers`;
    updateAlertBanner(health);
    if (state.backends.length) renderBackends();
  } else {
    setHeaderChips([{ text: "gateway unreachable", tone: "bad" }]);
    setRuntime("rt-gateway", "unreachable", "bad");
    setRuntime("rt-gpu", "unknown", "warn");
    setRuntime("rt-kernel", "unknown", "warn");
    setRuntime("rt-memory", "unknown", "warn");
  }

  if (status) {
    const loaded = status.modules ? status.modules.loaded : 0;
    const total = status.modules ? status.modules.total : 0;
    setRuntime("rt-kernel", `${loaded}/${total} modules`, loaded === total ? "ok" : "warn");
  }

  const pluginEntries = Array.isArray(plugins)
    ? plugins.filter((entry) => entry.kind === "plugin")
    : [];
  if (pluginEntries.length) {
    const ok = pluginEntries.filter((entry) => entry.ok).length;
    setRuntime("rt-plugins", `${ok}/${pluginEntries.length} plugins`, ok === pluginEntries.length ? "ok" : "warn");
    renderPluginsList(pluginEntries, mcpData);
  } else {
    setRuntime("rt-plugins", "none discovered", "warn");
  }

  if (automation && typeof automation === "object") {
    const armed = automation.armed ? "armed" : "disarmed";
    const enabled = automation.enabled ? "enabled" : "disabled";
    setRuntime("rt-automation", `${enabled} · ${armed}${automation.safe_mode ? " · safe" : ""}`, automation.armed ? "warn" : "");
  } else {
    setRuntime("rt-automation", "unavailable", "warn");
  }

  if (security && typeof security === "object") {
    const connected = security.connected ? "connected" : "offline";
    setRuntime("rt-security", `${security.enabled ? "enabled" : "disabled"} · ${connected}`, security.connected ? "ok" : "");
  } else {
    setRuntime("rt-security", "unavailable", "warn");
  }

  if (sysInfo && typeof sysInfo === "object") {
    setRuntime("rt-os", `${sysInfo.os || "?"} ${sysInfo.os_release || ""}`.trim(), "");
    const cpu = sysInfo.cpu || {};
    const cpuPct = cpu.percent;
    setRuntime(
      "rt-cpu",
      cpuPct === undefined || cpuPct === null ? `${cpu.logical || "?"} cores` : `${cpuPct}% · ${cpu.logical || "?"} cores`,
      cpuPct > 90 ? "warn" : "",
    );
    setMeter("meter-cpu-val", "meter-cpu-bar", cpuPct || 0, cpuPct == null ? "n/a" : `${cpuPct}%`);

    const mem = sysInfo.memory || {};
    const memPct = mem.percent;
    setRuntime("rt-ram", memPct === undefined || memPct === null ? "unknown" : `${memPct}% used`, memPct > 90 ? "warn" : "");
    setMeter("meter-ram-val", "meter-ram-bar", memPct || 0, memPct == null ? "n/a" : `${memPct}%`);
  }

  if (schedules && typeof schedules === "object") {
    const count = schedules.count || 0;
    setRuntime(
      "rt-schedules",
      `${schedules.enabled ? "enabled" : "disabled"} · ${count} job${count === 1 ? "" : "s"}${schedules.loop_running ? " · active" : ""}`,
      schedules.enabled ? "ok" : "",
    );
  }

  loadActivity();
}

function renderPluginsList(pluginEntries, mcpData) {
  const list = $("#plugins-list");
  const summary = $("#plugins-summary");
  if (!list) return;
  list.replaceChildren();
  const servers = mcpData && Array.isArray(mcpData.servers) ? mcpData.servers : [];
  if (summary) {
    summary.textContent = `${pluginEntries.length} plugins · ${servers.length} MCP servers`;
  }
  for (const s of servers) {
    const card = node("li", "plugin-card");
    const top = node("div", "plugin-card-top");
    top.append(node("strong", "", `MCP · ${s.name}`));
    top.append(node("span", `badge ${s.enabled ? "hot" : ""}`, s.enabled ? s.transport : "disabled"));
    card.append(top);
    card.append(node("div", "plugin-card-meta", `transport: ${s.transport || "stdio"}`));
    list.append(card);
  }
  for (const p of pluginEntries) {
    const card = node("li", "plugin-card");
    const top = node("div", "plugin-card-top");
    top.append(node("span", "", p.name));
    top.append(node("span", `badge ${p.setup ? "hot" : ""}`, `${p.tools || 0} tools`));
    card.append(top);
    if (Array.isArray(p.capabilities) && p.capabilities.length) {
      card.append(node("div", "plugin-card-meta", p.capabilities.join(" · ")));
    }
    list.append(card);
  }
}

// ── Activity Feed ─────────────────────────────────────────────────────────────

function renderActivityFeed() {
  const list = $("#activity-list");
  if (!list) return;
  list.replaceChildren();
  const runs = Array.isArray(state.lastActivity.runs) ? state.lastActivity.runs : [];
  const wa = Array.isArray(state.lastActivity.whatsapp) ? state.lastActivity.whatsapp : [];
  const filter = state.activityFilter;
  let rendered = 0;

  if (filter === "all" || filter === "wa") {
    for (const item of wa) {
      rendered += 1;
      const li = node("li", "activity-item");
      const top = node("div", "activity-top");
      top.append(node("span", "", `WhatsApp · …${item.sender_last4 || "????"}`));
      top.append(node("span", "", item.decision || "ok"));
      li.append(top);
      const sentTxt = fmtTime(item.sent_at || item.timestamp);
      const repTxt = fmtTime(item.replied_at || item.timestamp);
      if (sentTxt || repTxt) {
        li.append(node("div", "activity-times", `Sent: ${sentTxt || "n/a"} · Reply: ${repTxt || "n/a"}`));
      }
      li.append(node("div", "activity-msg", `In: ${item.message || ""}`));
      li.append(node("div", "activity-reply", `AI: ${item.reply || ""}`));
      list.append(li);
    }
  }

  if (filter === "all" || filter === "runs") {
    for (const run of runs) {
      rendered += 1;
      const li = node("li", "activity-item");
      const top = node("div", "activity-top");
      top.append(node("span", "", `Work List · ${run.status}`));
      top.append(node("span", "", run.backend || "auto"));
      li.append(top);
      const sentTxt = fmtTime(run.sent_at);
      const repTxt = fmtTime(run.replied_at);
      if (sentTxt || repTxt) {
        li.append(node("div", "activity-times", `Sent: ${sentTxt || "n/a"} · Reply: ${repTxt || "n/a"}`));
      }
      li.append(node("div", "activity-msg", run.goal || ""));
      const stepSummary = (run.steps || []).map((s) => `${s.tool}[${s.status}]`).join(", ");
      if (stepSummary) li.append(node("div", "activity-steps", stepSummary));
      if (run.final_answer) li.append(node("div", "activity-reply", run.final_answer.slice(0, 220)));
      list.append(li);
    }
  }

  if (!rendered) {
    list.append(node("li", "muted", "No activity matching this filter yet."));
  }
}

async function loadActivity() {
  try {
    const data = await api("/api/activity?limit=20");
    state.lastActivity = {
      runs: Array.isArray(data.runs) ? data.runs : [],
      whatsapp: Array.isArray(data.whatsapp) ? data.whatsapp : [],
    };
    renderActivityFeed();
  } catch (error) {
    const list = $("#activity-list");
    if (list) list.replaceChildren(node("li", "muted", `Activity unavailable: ${error.message}`));
  }
}

// ── Transcript, Worklist & Streaming Live Updates ─────────────────────────────

function appendMessage(role, text, options = {}) {
  const empty = $("#empty-state");
  if (empty) empty.remove();

  const bubble = node("div", `msg ${role}${options.degraded ? " degraded" : ""}`.trim());
  bubble.append(role === "assistant" ? buildRichContent(text) : node("div", "content", text));
  if (options.meta) bubble.append(node("div", "meta", options.meta));

  const transcript = $("#transcript");
  transcript.append(bubble);
  transcript.scrollTop = transcript.scrollHeight;
  return bubble;
}

async function loadHistory() {
  try {
    const data = await api(`/api/memory/history?session_id=${encodeURIComponent(state.sessionId)}&limit=30`);
    const turns = Array.isArray(data.turns) ? data.turns : [];
    const transcript = $("#transcript");
    transcript.replaceChildren();
    if (!turns.length) {
      const empty = node("div", "empty");
      empty.id = "empty-state";
      empty.append(node("div", "empty-core", "J1"));
      empty.append(node("strong", "", "Ready for instructions"));
      empty.append(node("span", "", "Ask a question in Chat mode or give a multi-step goal in Auto Work List mode."));
      transcript.append(empty);
      return;
    }
    for (const turn of turns) {
      const meta = turn.metadata || {};
      const sentTxt = fmtTime(meta.sent_at || turn.timestamp);
      const replyTxt = fmtTime(meta.replied_at || turn.timestamp);
      if (turn.user_input) {
        appendMessage("user", turn.user_input, {
          meta: sentTxt ? `Sent: ${sentTxt}` : undefined,
        });
      }
      if (turn.assistant_response) {
        const metaParts = [];
        if (meta.backend) metaParts.push(meta.backend);
        if (meta.source) metaParts.push(meta.source);
        if (sentTxt) metaParts.push(`Sent: ${sentTxt}`);
        if (replyTxt) metaParts.push(`Reply: ${replyTxt}`);
        appendMessage("assistant", turn.assistant_response, {
          meta: metaParts.join(" · "),
        });
      }
    }
  } catch {
    // preserve current transcript
  }
}

function startNewChat() {
  const id = "web-" + Math.random().toString(36).slice(2, 10);
  localStorage.setItem(SESSION_KEY, id);
  state.sessionId = id;
  $("#session-label").textContent = id;
  loadHistory();
}

async function clearCurrentChat() {
  try {
    await api("/api/chat/clear", {
      method: "POST",
      body: JSON.stringify({ scope: "session", session_id: state.sessionId }),
    });
    setLiveStatus("History cleared");
    await loadHistory();
    await loadActivity();
  } catch (error) {
    setLiveStatus(`Clear failed: ${error.message}`);
  }
}

async function clearActivityHistory() {
  const filter = state.activityFilter || "all";
  try {
    if (filter === "wa") {
      await api("/api/chat/clear", { method: "POST", body: JSON.stringify({ scope: "whatsapp" }) });
    } else if (filter === "runs") {
      await api("/api/chat/clear", { method: "POST", body: JSON.stringify({ scope: "worklists" }) });
    } else {
      await api("/api/chat/clear", { method: "POST", body: JSON.stringify({ scope: "whatsapp" }) });
      await api("/api/chat/clear", { method: "POST", body: JSON.stringify({ scope: "worklists" }) });
    }
    setLiveStatus("Activity history cleared");
    await loadActivity();
  } catch (error) {
    setLiveStatus(`Clear failed: ${error.message}`);
  }
}

function sendOptions() {
  const backend = $("#backend-select").value || null;
  const modeEl = $("#mode-select");
  const mode = modeEl ? modeEl.value : "chat";
  const toggleEl = $("#auto-caution-toggle");
  const autoApprove = toggleEl ? Boolean(toggleEl.checked) : true;
  return {
    session_id: state.sessionId,
    message: "",
    backend,
    mode,
    auto_approve_caution: autoApprove,
    approved_dangerous: autoApprove,
  };
}

function renderWorklist(container, result) {
  if (!Array.isArray(result.steps) || !result.steps.length) return;
  const existing = container.querySelector(".worklist");
  if (existing) existing.remove();

  const box = node("div", "worklist");
  const header = node("div", "worklist-head");
  header.append(node("span", "", `Work List (${result.status || "done"})`));
  const doneCount = result.steps.filter((s) => s.status === "done").length;
  header.append(node("span", "", `${doneCount}/${result.steps.length} steps`));
  box.append(header);

  const ul = node("ul", "worklist-steps");
  for (const step of result.steps) {
    const li = node("li", `step step-${step.status}`);
    li.append(node("span", "step-badge", step.status));
    li.append(node("span", "step-title", `${step.id}. ${step.title} (${step.tool})`));
    if (typeof step.duration_ms === "number" && step.duration_ms > 0) {
      li.append(node("span", "step-dur", `${Math.round(step.duration_ms)} ms`));
    }
    if (step.error) li.append(node("div", "step-err", step.error));
    if (step.result !== undefined && step.result !== null) {
      const det = node("details", "step-details");
      det.append(node("summary", "", "Inspect output"));
      const pre = node("pre");
      pre.textContent = typeof step.result === "string"
        ? step.result.slice(0, 1200)
        : JSON.stringify(step.result, null, 2).slice(0, 1600);
      det.append(pre);
      li.append(det);
    }
    ul.append(li);
  }
  box.append(ul);

  if (result.status === "awaiting_approval" && result.run_id) {
    state.pendingApprovalRunId = result.run_id;
    const actions = node("div", "approval-actions");
    const pendingTool = String(result.pending_step?.tool || "").toLowerCase();
    const isDelete = pendingTool.includes("file_trash") || pendingTool.includes("file_delete") || pendingTool === "system.shell";
    const approveBtn = node("button", "", isDelete ? "Yes (Delete)" : "Yes (Confirm)");
    approveBtn.type = "button";
    const denyBtn = node("button", "ghost", "No (Cancel)");
    denyBtn.type = "button";
    const cancelBtn = node("button", "danger-btn", "Cancel Run");
    cancelBtn.type = "button";

    const disableAll = () => {
      approveBtn.disabled = true;
      denyBtn.disabled = true;
      cancelBtn.disabled = true;
    };

    approveBtn.addEventListener("click", async () => {
      disableAll();
      try {
        const updated = await api("/api/agent/approve", {
          method: "POST",
          body: JSON.stringify({ run_id: result.run_id, approved: true }),
        });
        state.pendingApprovalRunId = updated.status === "awaiting_approval" ? updated.run_id : null;
        renderAssistantPayload(container, {
          response: updated.final_answer || (updated.status === "awaiting_approval" && updated.pending_step
            ? `Confirm delete (${updated.pending_step.tool}): reply y/n or click Yes`
            : `Run ${updated.status}`),
          ...updated,
        });
      } catch (err) {
        actions.replaceChildren(node("span", "step-err", err.message));
      }
    });

    denyBtn.addEventListener("click", async () => {
      disableAll();
      try {
        const updated = await api("/api/agent/approve", {
          method: "POST",
          body: JSON.stringify({ run_id: result.run_id, approved: false }),
        });
        state.pendingApprovalRunId = updated.status === "awaiting_approval" ? updated.run_id : null;
        renderAssistantPayload(container, {
          response: updated.final_answer || `Run ${updated.status}`,
          ...updated,
        });
      } catch (err) {
        actions.replaceChildren(node("span", "step-err", err.message));
      }
    });

    cancelBtn.addEventListener("click", async () => {
      disableAll();
      try {
        const updated = await api("/api/agent/cancel", {
          method: "POST",
          body: JSON.stringify({ run_id: result.run_id }),
        });
        state.pendingApprovalRunId = null;
        renderAssistantPayload(container, {
          response: updated.final_answer || "Work list cancelled.",
          ...updated,
          available: true,
        });
      } catch (err) {
        actions.replaceChildren(node("span", "step-err", err.message));
      }
    });

    actions.append(approveBtn, denyBtn, cancelBtn);
    box.append(actions);
  } else if (result.run_id && state.pendingApprovalRunId === result.run_id) {
    state.pendingApprovalRunId = null;
  }
  container.append(box);
}

async function speakText(text) {
  const clean = String(text || "").trim();
  if (!clean) return;
  try {
    await api("/api/tts/speak", {
      method: "POST",
      body: JSON.stringify({ text: clean.slice(0, 600) }),
    });
  } catch {
    // Voice hardware / TTS optional; ignore silently
  }
}

function renderAssistantPayload(bubble, result) {
  bubble.classList.remove("pending");
  bubble.replaceChildren();
  bubble.append(buildRichContent(result.response || "(empty response)"));
  if (result.degraded_reason) bubble.classList.add("degraded");
  renderWorklist(bubble, result);

  const meta = [];
  if (result.backend) meta.push(result.backend);
  if (result.model) meta.push(result.model);
  if (Array.isArray(result.agents_used) && result.agents_used.length) {
    meta.push(`Agents: ${result.agents_used.map((a) => String(a).split(":")[0]).join(", ")}`);
  }
  meta.push(result.available ? "ready" : "degraded");
  if (result.sent_at) meta.push(`Sent: ${fmtTime(result.sent_at)}`);
  if (result.replied_at) meta.push(`Reply: ${fmtTime(result.replied_at)}`);
  if (result.memories_used) meta.push(`${result.memories_used} memories`);

  const metaRow = node("div", "meta");
  metaRow.append(node("span", "", meta.join(" · ")));
  if (result.response) {
    const speakBtn = node("button", "ghost", "Speak");
    speakBtn.type = "button";
    speakBtn.addEventListener("click", () => speakText(result.response));
    metaRow.append(speakBtn);
  }
  bubble.append(metaRow);
}

async function cancelActiveRun() {
  if (!state.activeRunId) return;
  const btn = $("#cancel-live");
  if (btn) btn.disabled = true;
  try {
    await api("/api/agent/cancel", {
      method: "POST",
      body: JSON.stringify({ run_id: state.activeRunId }),
    });
    setLiveStatus("Cancelled");
  } catch {
    // ignore if already finished
  }
}

async function sendMessage(event) {
  event.preventDefault();
  if (state.busy) return;

  const input = $("#message");
  const message = input.value.trim();
  if (!message) return;

  state.busy = true;
  state.activeRunId = null;
  state.liveSteps = [];
  $("#send").disabled = true;
  input.value = "";
  setLiveStatus("Thinking / planning…");

  const clientSentIso = new Date().toISOString();
  appendMessage("user", message, { meta: `Sent: ${fmtTime(clientSentIso)}` });
  const pending = appendMessage("assistant", "Planning & executing…", { meta: "waiting for model router" });
  pending.classList.add("pending");
  state.pendingBubble = pending;

  try {
    const confirmMatch = state.pendingApprovalRunId && /^(y|yes|ok|okay|confirm|approve|n|no|deny|cancel)$/i.exec(message);
    let result;
    if (confirmMatch) {
      const approved = /^(y|yes|ok|okay|confirm|approve)$/i.test(confirmMatch[1]);
      const updated = await api("/api/agent/approve", {
        method: "POST",
        body: JSON.stringify({ run_id: state.pendingApprovalRunId, approved }),
      });
      state.pendingApprovalRunId = updated.status === "awaiting_approval" ? updated.run_id : null;
      result = {
        response: updated.final_answer || `Run ${updated.status}`,
        ...updated,
      };
    } else {
      const payload = { ...sendOptions(), message };
      result = await api("/api/chat", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.pendingApprovalRunId = result.status === "awaiting_approval" ? result.run_id : null;
    }

    state.pendingBubble = null;
    state.activeRunId = null;
    $("#cancel-live")?.classList.add("hidden");
    renderAssistantPayload(pending, result);
    setLiveStatus("Ready");
    if ($("#tts-toggle")?.checked && result.response) {
      speakText(result.response);
    }
    loadActivity();
    loadRuntime();
  } catch (error) {
    state.pendingBubble = null;
    state.activeRunId = null;
    $("#cancel-live")?.classList.add("hidden");
    pending.classList.remove("pending");
    pending.classList.add("degraded");
    pending.replaceChildren();
    pending.append(buildRichContent("Chat request failed."));
    pending.append(node("div", "meta", error.message));
    setLiveStatus("Error");
  } finally {
    state.busy = false;
    $("#send").disabled = false;
    input.focus();
  }
}

// ── Live Event Stream ─────────────────────────────────────────────────────────

function handleLiveEvent(msg) {
  if (!msg || typeof msg !== "object") return;
  const evType = msg.type;
  const data = msg.data || {};
  if (
    state.busy &&
    state.pendingBubble &&
    (data.session_id === state.sessionId || (state.activeRunId && data.run_id === state.activeRunId))
  ) {
    if (evType === "agent.plan") {
      state.activeRunId = data.run_id || state.activeRunId;
      state.liveSteps = Array.isArray(data.steps) ? data.steps : [];
      if (state.activeRunId) {
        const cancelBtn = $("#cancel-live");
        if (cancelBtn) {
          cancelBtn.classList.remove("hidden");
          cancelBtn.disabled = false;
        }
      }
      setLiveStatus(state.liveSteps.length ? `Executing ${state.liveSteps.length} steps…` : "Generating answer…");
      renderWorklist(state.pendingBubble, { status: data.status || "running", steps: state.liveSteps, run_id: state.activeRunId });
    } else if (evType === "agent.step_start" || evType === "agent.step_done") {
      const step = data.step;
      if (step && Array.isArray(state.liveSteps)) {
        const idx = state.liveSteps.findIndex((s) => s.id === step.id);
        if (idx >= 0) state.liveSteps[idx] = step;
        else state.liveSteps.push(step);
        setLiveStatus(`Step ${step.id}: ${step.tool} (${step.status})`);
        renderWorklist(state.pendingBubble, { status: "running", steps: state.liveSteps, run_id: state.activeRunId });
      }
    }
  }
  if (evType && (evType.startsWith("whatsapp.") || evType.startsWith("scheduler.") || evType === "agent.done")) {
    loadActivity();
  }
}

function connectEventsStream() {
  const tok = localStorage.getItem(TOKEN_KEY);
  const pill = $("#ws-status");
  if (!tok) {
    if (pill) pill.classList.remove("live");
    return;
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  try {
    if (state.eventsWs && state.eventsWs.readyState <= 1) state.eventsWs.close();
    const ws = new WebSocket(`${proto}//${location.host}/api/ws/__events__?token=${encodeURIComponent(tok)}`);
    state.eventsWs = ws;
    ws.onopen = () => {
      if (pill) pill.classList.add("live");
    };
    ws.onmessage = (event) => {
      try {
        handleLiveEvent(JSON.parse(event.data));
      } catch {
        // ignore non-json frames
      }
    };
    ws.onclose = () => {
      if (pill) pill.classList.remove("live");
      setTimeout(connectEventsStream, 10000);
    };
  } catch {
    if (pill) pill.classList.remove("live");
  }
}

// ── Voice Input (Web Speech fallback + Server STT) ────────────────────────────

function toggleMic() {
  const btn = $("#mic-btn");
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (SpeechRec) {
    if (state.speechRec) {
      state.speechRec.stop();
      return;
    }
    const rec = new SpeechRec();
    rec.lang = "en-US";
    rec.interimResults = false;
    state.speechRec = rec;
    btn?.classList.add("recording");
    setLiveStatus("Listening…");
    rec.onresult = (ev) => {
      const text = ev.results?.[0]?.[0]?.transcript || "";
      if (text) {
        const input = $("#message");
        input.value = (input.value ? input.value + " " : "") + text;
      }
    };
    rec.onend = () => {
      state.speechRec = null;
      btn?.classList.remove("recording");
      setLiveStatus("Ready");
    };
    rec.start();
    return;
  }
  setLiveStatus("Browser voice unavailable");
}

// ── Init & Event Binding ──────────────────────────────────────────────────────

function bindEvents() {
  $("#chat-form").addEventListener("submit", sendMessage);
  $("#message").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      $("#chat-form").requestSubmit();
    }
  });

  $("#auth-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const val = ($("#token-input")?.value || "").trim();
    if (!val) return;
    localStorage.setItem(TOKEN_KEY, val);
    $("#token-input").value = "";
    hideAuthBanner();
    connectEventsStream();
    loadModels();
    loadRuntime();
    loadHistory();
  });

  $("#dismiss-alert")?.addEventListener("click", () => {
    state.alertDismissed = true;
    $("#runtime-alert")?.classList.add("hidden");
  });

  $("#refresh-models").addEventListener("click", loadModels);
  $("#refresh-runtime").addEventListener("click", loadRuntime);
  $("#refresh-activity")?.addEventListener("click", loadActivity);
  $("#clear-activity")?.addEventListener("click", clearActivityHistory);
  $("#refresh-plugins")?.addEventListener("click", loadRuntime);
  $("#refresh-memory-pane")?.addEventListener("click", loadMemoryPane);
  $("#fact-form")?.addEventListener("submit", saveMemoryFact);
  $("#kill-all-btn")?.addEventListener("click", killAllRuns);
  $("#clear-chat")?.addEventListener("click", clearCurrentChat);
  $("#new-chat")?.addEventListener("click", startNewChat);
  $("#cancel-live")?.addEventListener("click", cancelActiveRun);
  $("#mic-btn")?.addEventListener("click", toggleMic);
  $("#memory-form")?.addEventListener("submit", searchMemory);
  $("#backend-select").addEventListener("change", () => {
    renderBackends();
    renderRouting();
  });

  for (const chip of $$(".quick-chip")) {
    chip.addEventListener("click", () => {
      const promptText = chip.getAttribute("data-prompt") || "";
      const input = $("#message");
      if (input) {
        input.value = promptText;
        input.focus();
      }
    });
  }

  for (const tab of $$(".tab")) {
    tab.addEventListener("click", () => {
      const target = tab.getAttribute("data-tab");
      for (const t of $$(".tab")) {
        const active = t === tab;
        t.classList.toggle("active", active);
        t.setAttribute("aria-selected", active ? "true" : "false");
      }
      for (const pane of $$(".tab-pane")) {
        pane.classList.toggle("active", pane.id === `pane-${target}`);
      }
      if (target === "memory") loadMemoryPane();
    });
  }

  for (const pill of $$(".filter-pills .pill")) {
    pill.addEventListener("click", () => {
      state.activityFilter = pill.getAttribute("data-filter") || "all";
      for (const p of $$(".filter-pills .pill")) {
        p.classList.toggle("active", p === pill);
      }
      renderActivityFeed();
    });
  }
}

function init() {
  $("#session-label").textContent = state.sessionId;
  bindEvents();
  loadModels();
  loadRuntime();
  loadHistory();
  connectEventsStream();
  setInterval(loadRuntime, 30000);
  setInterval(loadActivity, 10000);
}

async function killAllRuns() {
  try {
    const res = await api("/api/agent/kill_all", { method: "POST", body: JSON.stringify({}) });
    state.pendingApprovalRunId = null;
    state.activeRunId = null;
    $("#cancel-live")?.classList.add("hidden");
    setLiveStatus(`Kill Switch: stopped ${res.cancelled_count || 0} run(s)`);
    loadActivity();
  } catch (err) {
    setLiveStatus(`Kill failed: ${err.message}`);
  }
}

async function loadMemoryPane() {
  const box = $("#memory-pane-body");
  if (!box) return;
  try {
    const data = await api("/api/memory/facts");
    box.replaceChildren();
    const facts = Array.isArray(data.facts) ? data.facts : [];
    const hist = Array.isArray(data.history) ? data.history : [];
    const procs = Array.isArray(data.procedures) ? data.procedures : [];
    const refs = Array.isArray(data.reflexions) ? data.reflexions : [];

    const addGroup = (title, items, renderItem) => {
      const h = node("div", "mem-section-title", `${title} (${items.length})`);
      box.append(h);
      if (!items.length) {
        box.append(node("div", "muted", "None yet."));
        return;
      }
      const ul = node("ul", "memory-results");
      for (const item of items.slice(0, 20)) ul.append(renderItem(item));
      box.append(ul);
    };

    addGroup("Active Facts", facts, (f) => {
      const li = node("li", "memory-item fact-row");
      const textWrap = node("div", "");
      textWrap.append(node("div", "mem-meta", `${f.category} · ${f.key}`));
      textWrap.append(node("div", "mem-text", String(f.value || "")));
      const delBtn = node("button", "ghost", "Delete");
      delBtn.type = "button";
      delBtn.addEventListener("click", async () => {
        await api(`/api/memory/facts/${encodeURIComponent(f.category)}/${encodeURIComponent(f.key)}`, { method: "DELETE" });
        loadMemoryPane();
      });
      li.append(textWrap, delBtn);
      return li;
    });

    addGroup("Superseded History", hist, (hItem) => {
      const li = node("li", "memory-item");
      li.append(node("div", "mem-meta", `${hItem.category} · ${hItem.key} (replaced)`));
      li.append(node("div", "mem-text", String(hItem.value || "")));
      return li;
    });

    addGroup("Procedural Playbooks", procs, (p) => {
      const li = node("li", "memory-item");
      li.append(node("div", "mem-meta", p.name || "playbook"));
      li.append(node("div", "mem-text", String(p.playbook || "")));
      return li;
    });

    addGroup("Reflexion Lessons", refs, (r) => {
      const li = node("li", "memory-item");
      li.append(node("div", "mem-meta", r.tool || "lesson"));
      li.append(node("div", "mem-text", String(r.rule || "")));
      return li;
    });
  } catch (err) {
    box.replaceChildren(node("div", "step-err", `Failed to load memory: ${err.message}`));
  }
}

async function saveMemoryFact(event) {
  event.preventDefault();
  const category = ($("#fact-category")?.value || "user").trim() || "user";
  const key = ($("#fact-key")?.value || "").trim();
  const value = ($("#fact-value")?.value || "").trim();
  if (!key || !value) return;
  try {
    await api("/api/memory/facts", {
      method: "POST",
      body: JSON.stringify({ category, key, value }),
    });
    $("#fact-key").value = "";
    $("#fact-value").value = "";
    loadMemoryPane();
  } catch (err) {
    setLiveStatus(`Save fact failed: ${err.message}`);
  }
}

document.addEventListener("DOMContentLoaded", init);
