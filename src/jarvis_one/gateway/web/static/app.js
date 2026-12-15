const $ = (selector) => document.querySelector(selector);

const SESSION_KEY = "jarvis.session_id";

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
  busy: false,
};

async function api(path, options = {}) {
  const { headers: extraHeaders, ...rest } = options;
  const doFetch = () => {
    const headers = { "Content-Type": "application/json", ...(extraHeaders || {}) };
    const tok = localStorage.getItem("jarvis.gateway_token");
    if (tok && !headers.Authorization) headers.Authorization = `Bearer ${tok}`;
    return fetch(path, { headers, ...rest });
  };
  let response = await doFetch();
  if (response.status === 401) {
    const tok = prompt("JARVIS gateway token required:");
    if (tok) {
      localStorage.setItem("jarvis.gateway_token", tok);
      response = await doFetch();
    }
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
  return payload;
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function setChip(text, tone) {
  const container = $("#health-chips");
  container.replaceChildren();
  const chip = node("span", `chip ${tone || ""}`.trim(), text);
  container.append(chip);
}

// ── models ──────────────────────────────────────────────────────────────────

function renderBackends() {
  const list = $("#backend-list");
  const select = $("#backend-select");
  list.replaceChildren();

  const previous = state.routing ? state.routing.default : null;
  select.replaceChildren(new Option("Auto (recommended)", ""));

  if (!state.backends.length) {
    const item = node("li", "muted", "No backends configured.");
    list.append(item);
    return;
  }

  for (const backend of state.backends) {
    const option = new Option(
      `${backend.name}${backend.available ? "" : " — offline"}`,
      backend.name,
    );
    select.append(option);

    const item = node("li", "backend");
    const top = node("div", "backend-top");
    const name = node("span", "backend-name");
    name.append(node("span", `dot ${backend.available ? "up" : ""}`.trim()));
    name.append(node("span", "", backend.name));
    top.append(name);

    const tags = node("span", "badge", backend.available ? "online" : "offline");
    top.append(tags);
    item.append(top);

    const bits = [];
    if (backend.kind) bits.push(backend.kind);
    if (backend.local) bits.push("local");
    if (!backend.available && backend.reason) bits.push(backend.reason);
    if (backend.available && backend.model) bits.push(backend.model);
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
        : `Pinned to ${backend.name}, which is offline: ${backend.reason || "no reason reported"}.`;
      return;
    }
  }

  if (!routing) {
    hint.textContent = "Routing information unavailable.";
    return;
  }
  const preference = (routing.preference || []).join(" → ");
  const ready = (routing.available || []).length;
  hint.textContent =
    `${ready}/${state.backends.length} online · default ${routing.default || "n/a"}` +
    (preference ? ` · order ${preference}` : "");
}

async function loadModels() {
  try {
    const result = await api("/api/models/backends");
    state.backends = result.backends || [];
    state.routing = result.routing || null;
    renderBackends();
    renderRouting();
  } catch (error) {
    $("#backend-list").replaceChildren(
      node("li", "muted", `Could not load backends: ${error.message}`),
    );
    $("#routing-hint").textContent = "Model router unavailable.";
  }
}

// ── runtime ─────────────────────────────────────────────────────────────────

function setRuntime(id, text, tone) {
  const element = document.getElementById(id);
  if (!element) return;
  element.textContent = text;
  element.className = tone || "";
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
  ]);

  const health = results[0].status === "fulfilled" ? results[0].value : null;
  const status = results[1].status === "fulfilled" ? results[1].value : null;
  const plugins = results[2].status === "fulfilled" ? results[2].value : [];
  const automation = results[3].status === "fulfilled" ? results[3].value : null;
  const security = results[4].status === "fulfilled" ? results[4].value : null;
  const sysInfo = results[5].status === "fulfilled" ? results[5].value : null;
  const schedules = results[6].status === "fulfilled" ? results[6].value : null;

  if (health) {
    setChip(`gateway ok · ${health.modules} modules`, "ok");
    setRuntime("rt-gateway", "ok", "ok");
    setRuntime("rt-kernel", `${health.modules} modules`, "ok");

    const memory = health.memory || {};
    const tiers = ["working", "episodic_sqlite", "semantic_sqlite", "archival_vector", "graph"];
    const up = tiers.filter((tier) => memory[tier] === true || memory[tier] === "ok").length;
    setRuntime("rt-memory", `${up}/${tiers.length} tiers`, up === tiers.length ? "ok" : "warn");
  } else {
    setChip("gateway unreachable", "bad");
    setRuntime("rt-gateway", "unreachable", "bad");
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
  } else {
    setRuntime("rt-plugins", "none discovered", "warn");
  }

  if (automation && typeof automation === "object") {
    const armed = automation.armed ? "armed" : "disarmed";
    const enabled = automation.enabled ? "enabled" : "disabled";
    setRuntime(
      "rt-automation",
      `${enabled} · ${armed}${automation.safe_mode ? " · safe" : ""}`,
      automation.armed ? "warn" : "",
    );
  } else {
    setRuntime("rt-automation", "unavailable", "warn");
  }

  if (security && typeof security === "object") {
    const connected = security.connected ? "connected" : "offline";
    setRuntime(
      "rt-security",
      `${security.enabled ? "enabled" : "disabled"} · ${connected}`,
      security.connected ? "ok" : "",
    );
  } else {
    setRuntime("rt-security", "unavailable", "warn");
  }

  if (sysInfo && typeof sysInfo === "object") {
    setRuntime(
      "rt-os",
      `${sysInfo.os || "?"} ${sysInfo.os_release || ""}`.trim(),
      "",
    );
    const cpu = sysInfo.cpu || {};
    setRuntime(
      "rt-cpu",
      cpu.percent === undefined || cpu.percent === null
        ? `${cpu.logical || "?"} cores`
        : `${cpu.percent}% · ${cpu.logical || "?"} cores`,
      cpu.percent > 90 ? "warn" : "",
    );
    const mem = sysInfo.memory || {};
    setRuntime(
      "rt-ram",
      mem.percent === undefined || mem.percent === null
        ? "unknown"
        : `${mem.percent}% used`,
      mem.percent > 90 ? "warn" : "",
    );
  } else {
    setRuntime("rt-os", "unavailable", "warn");
    setRuntime("rt-cpu", "unavailable", "warn");
    setRuntime("rt-ram", "unavailable", "warn");
  }

  if (schedules && typeof schedules === "object") {
    const count = schedules.count || 0;
    setRuntime(
      "rt-schedules",
      `${schedules.enabled ? "enabled" : "disabled"} · ${count} job${count === 1 ? "" : "s"}${schedules.loop_running ? " · loop on" : ""}`,
      schedules.enabled ? "ok" : "",
    );
  } else {
    setRuntime("rt-schedules", "unavailable", "warn");
  }
}

// ── chat ────────────────────────────────────────────────────────────────────

function appendMessage(role, text, options = {}) {
  const empty = $("#empty-state");
  if (empty) empty.remove();

  const bubble = node("div", `msg ${role}${options.degraded ? " degraded" : ""}`.trim());
  bubble.append(node("div", "content", text));
  if (options.meta) bubble.append(node("div", "meta", options.meta));

  const transcript = $("#transcript");
  transcript.append(bubble);
  transcript.scrollTop = transcript.scrollHeight;
  return bubble;
}

function sendOptions() {
  const backend = $("#backend-select").value || null;
  return { session_id: state.sessionId, message: "", backend };
}

async function sendMessage(event) {
  event.preventDefault();
  if (state.busy) return;

  const input = $("#message");
  const message = input.value.trim();
  if (!message) return;

  state.busy = true;
  $("#send").disabled = true;
  input.value = "";
  appendMessage("user", message);
  const pending = appendMessage("assistant", "Generating…", { meta: "waiting for backend" });
  pending.classList.add("pending");

  try {
    const payload = { ...sendOptions(), message };
    const result = await api("/api/chat", {
      method: "POST",
      body: JSON.stringify(payload),
    });

    pending.classList.remove("pending");
    pending.replaceChildren();
    pending.append(node("div", "content", result.response || "(empty response)"));
    if (result.degraded_reason) pending.classList.add("degraded");

    const meta = [];
    if (result.backend) meta.push(result.backend);
    if (result.model) meta.push(result.model);
    meta.push(result.available ? "available" : "degraded");
    if (result.memories_used) meta.push(`${result.memories_used} memories`);
    pending.append(node("div", "meta", meta.join(" · ")));
  } catch (error) {
    pending.classList.remove("pending");
    pending.classList.add("degraded");
    pending.replaceChildren();
    pending.append(node("div", "content", "Chat request failed."));
    pending.append(node("div", "meta", error.message));
  } finally {
    state.busy = false;
    $("#send").disabled = false;
    input.focus();
  }
}

function bindEvents() {
  $("#chat-form").addEventListener("submit", sendMessage);

  $("#message").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      $("#chat-form").requestSubmit();
    }
  });

  $("#refresh-models").addEventListener("click", loadModels);
  $("#refresh-runtime").addEventListener("click", loadRuntime);
  $("#backend-select").addEventListener("change", renderRouting);
}

function init() {
  $("#session-label").textContent = state.sessionId;
  bindEvents();
  loadModels();
  loadRuntime();
  setInterval(loadRuntime, 30000);
}

document.addEventListener("DOMContentLoaded", init);
