const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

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
  activeView: "ops",
  backends: [],
  loadedBackends: [],
  routing: null,
  waTrace: [],
  waLivePending: new Map(), // session + timestamp -> pending exchange
  selectedWaKey: null, // null follows the newest exchange
  waRevision: 0,
  runs: [],
  selectedRunId: null,
  events: [],
  processes: [],
  pendingApproval: null, // { run_id, step, goal }
  activeRunId: null,
  busy: false,
  eventsWs: null,
  wsRetryMs: 1200,
  mediaRecorder: null,
  recordingChunks: [],
  fsPath: "D:\\",
  pendingTermExec: null,
};

// ── DOM & Format Helpers (XSS-safe) ───────────────────────────────────────────

function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(0, 19).replace("T", " ");
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function fmtDateTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(0, 19).replace("T", " ");
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function fmtBytes(bytes) {
  const n = Number(bytes || 0);
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let idx = 0;
  let val = n;
  while (val >= 1024 && idx < units.length - 1) { val /= 1024; idx += 1; }
  return `${val.toFixed(idx >= 3 ? 1 : 0)} ${units[idx]}`;
}

function fmtMs(ms) {
  const n = Number(ms);
  if (!Number.isFinite(n)) return "";
  return n >= 1000 ? `${(n / 1000).toFixed(2)}s` : `${Math.round(n)}ms`;
}

function fmtUptime(sec) {
  const s = Math.max(0, Math.floor(Number(sec || 0)));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return `${h}h ${m}m ${s % 60}s`;
}

function prettyJson(val, maxLen = 2600) {
  try {
    const raw = JSON.stringify(val, null, 2);
    return raw.length > maxLen ? raw.slice(0, maxLen) + "\n…(truncated)" : raw;
  } catch {
    return String(val ?? "");
  }
}

function roleTag(name) {
  const n = String(name || "").toLowerCase();
  if (n.includes("fast")) return "TRIAGE 1B";
  if (n.includes("lfm")) return "ROUTER 1.7B";
  if (n.includes("think")) return "REASON 2B";
  if (n.includes("coder")) return "CODER 2B";
  if (n.includes("brain")) return "PLANNER 4B";
  if (n.includes("local")) return "CHAT 4B";
  if (n.includes("vlm")) return "VISION 2B";
  if (n.includes("det")) return "FAST-PATH";
  return "";
}

// ── Auth & API Helper ─────────────────────────────────────────────────────────

function showAuthBanner() {
  $("#auth-banner")?.classList.remove("hidden");
  $("#token-input")?.focus();
}
function hideAuthBanner() {
  $("#auth-banner")?.classList.add("hidden");
}

function showAlert(msg, tone = "error") {
  const box = $("#runtime-alert");
  const txt = $("#runtime-alert-text");
  if (!box || !txt) return;
  txt.textContent = String(msg || "");
  box.className = "hud-banner alert" + (tone === "ok" ? " ok" : tone === "info" ? " info" : "");
}

async function api(path, options = {}) {
  const { headers: extraHeaders, ...rest } = options;
  const headers = { "Content-Type": "application/json", ...(extraHeaders || {}) };
  const tok = localStorage.getItem(TOKEN_KEY);
  if (tok && !headers.Authorization) headers.Authorization = `Bearer ${tok}`;
  const deadline = AbortSignal.timeout((rest.method || "GET") === "GET" ? 20000 : 360000);
  const signal = rest.signal ? AbortSignal.any([rest.signal, deadline]) : deadline;
  const res = await fetch(path, { headers, ...rest, signal });
  if (res.status === 401 && tok === localStorage.getItem(TOKEN_KEY)) {
    state.authRequired = true;
    clearTimeout(state.wsRetryTimer);
    showAuthBanner();
  }
  const ctype = res.headers.get("content-type") || "";
  const payload = ctype.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) {
    const detail = payload && typeof payload === "object" ? payload.detail : payload;
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return payload;
}

// ── Arc Reactor & Live Pipeline State ─────────────────────────────────────────

function setCoreState(mode, pillText, subText, channelText, modelText, thoughtText, stages = {}) {
  const hdr = $("#arc-header");
  const core = $("#arc-core");
  const pill = $("#core-state-pill");
  const sub = $("#arc-sub");
  if (hdr) hdr.dataset.mode = mode;
  if (core) core.dataset.mode = mode;
  if (pill) {
    pill.textContent = pillText;
    pill.className = "state-pill" + (mode === "wa" ? " ok" : mode === "thinking" || mode === "awaiting" ? " warn" : mode === "error" ? " bad" : "");
  }
  if (sub) sub.textContent = subText;
  if (channelText !== undefined && $("#lt-channel")) $("#lt-channel").textContent = channelText;
  if (modelText !== undefined && $("#lt-model")) $("#lt-model").textContent = modelText;
  if (thoughtText !== undefined && $("#lt-text")) $("#lt-text").textContent = thoughtText;

  $$("#live-pipeline .pipe-node").forEach((el) => {
    const st = el.dataset.stage;
    el.className = "pipe-node" + (stages[st] ? ` ${stages[st]}` : "");
  });
}

function setLiveStatus(text) {
  const el = $("#live-status-text");
  if (el) el.textContent = text;
}

function showApprovalBanner(runId, step, goal) {
  state.pendingApproval = { run_id: runId, step, goal };
  const banner = $("#approval-banner");
  const text = $("#approval-text");
  if (!banner || !text) return;
  const target = step?.arguments?.path || step?.arguments?.command || step?.arguments?.argv || step?.tool || "target";
  text.textContent = `Delete via ${step?.tool || "tool"}: ${typeof target === "string" ? target : JSON.stringify(target)} (Run ${runId})`;
  banner.classList.remove("hidden");
  setCoreState("awaiting", "DELETE [y/N]", "CONFIRM?", "CHANNEL: GATE", "SAFETY: y/N", `Waiting for confirmation before deleting: ${target}`, { in: "done", route: "done", think: "done", exec: "warn" });
}

function hideApprovalBanner() {
  state.pendingApproval = null;
  $("#approval-banner")?.classList.add("hidden");
}

async function resolveApproval(approved) {
  const pending = state.pendingApproval;
  if (!pending) return;
  try {
    await api("/api/agent/approve", {
      method: "POST",
      body: JSON.stringify({ run_id: pending.run_id, approved: Boolean(approved) }),
    });
    hideApprovalBanner();
    setCoreState(approved ? "executing" : "idle", approved ? "APPROVED" : "CANCELLED", approved ? "TRASHING" : "STANDBY");
    loadRuns();
    loadWhatsAppTrace();
  } catch (err) {
    showAlert(`Approval failed: ${err.message}`);
  }
}

async function loadBrowserLive() {
  try {
    const d = await api("/api/browser/live?screenshot=1");
    const meta = $("#browser-live-meta");
    const urlEl = $("#browser-live-url");
    const img = $("#browser-live-img");
    const empty = $("#browser-live-empty");
    const traceList = $("#browser-trace-list");
    const traceCnt = $("#browser-trace-count");
    const refCnt = $("#browser-ref-count");
    const refsPre = $("#browser-refs-pre");
    const hBox = $("#browser-handoff-box");
    const hTxt = $("#browser-handoff-text");
    const hBtn = $("#browser-handoff-resume-btn");

    if (meta) meta.textContent = d.active ? `ACTIVE · ${d.profile} · ${d.driver} · gen=${d.generation_id}` : `IDLE · ${d.profile} · ${d.driver}`;
    if (urlEl) urlEl.textContent = (d.url || d.title) ? `${d.active ? "" : "[Last Session] "}${d.title || "Untitled"} — ${d.url || ""}` : "No active page";
    if (img && empty) {
      if (d.screenshot_b64) {
        img.src = `data:image/png;base64,${d.screenshot_b64}`;
        img.style.display = "block";
        empty.style.display = "none";
      } else {
        img.style.display = "none";
        empty.style.display = "inline";
      }
    }
    if (hBox && hTxt && hBtn) {
      const pend = (d.pending_handoffs || [])[0];
      if (pend) {
        hBox.classList.remove("hidden");
        hTxt.textContent = `${pend.kind || "handoff"}: ${pend.reason || ""} (${pend.url || ""})`;
        hBtn.dataset.sessionId = pend.session_id || "";
      } else {
        hBox.classList.add("hidden");
      }
    }
    const actions = d.action_trace || [];
    if (traceCnt) traceCnt.textContent = `${actions.length} steps`;
    if (traceList) {
      traceList.replaceChildren();
      if (!actions.length) {
        traceList.append(node("li", "muted", "No browser actions yet."));
      } else {
        for (const a of [...actions].reverse()) {
          const desc = `${a.action || "act"} ${a.css_selector || ""} ${a.value ? `val=${String(a.value).slice(0, 40)}` : ""}`.trim();
          traceList.append(node("li", "mono", `${desc} — ${a.url || ""}`));
        }
      }
    }
    if (refCnt) refCnt.textContent = `${d.ref_count || 0} refs · ${(d.webmcp_tools || []).length} WebMCP`;
    if (refsPre) {
      const wm = (d.webmcp_tools || []).map((t) => `[WebMCP] ${t.name} (${t.kind}): ${t.description || ""}`).join("\n");
      refsPre.textContent = [wm, d.refs_preview || ""].filter(Boolean).join("\n\n") || "No indexed refs yet.";
    }
  } catch (e) {
    if ($("#browser-live-meta")) $("#browser-live-meta").textContent = `ERR: ${e.message || e}`;
  }
}

// ── Navigation Views ──────────────────────────────────────────────────────────

function switchView(name) {
  state.activeView = name;
  $$(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  $$(".hud-view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  if (name === "whatsapp") {
    $("#badge-wa")?.classList.add("hidden");
    $("#badge-wa").textContent = "0";
    loadWhatsAppStatus();
    loadWhatsAppTrace();
  } else if (name === "terminal") {
    loadFiles(state.fsPath || "D:\\");
  } else if (name === "worklists") {
    loadModels();
    loadRuns();
  } else if (name === "system") {
    loadSystemTelemetry();
    loadProcesses();
    loadAudit();
    loadLayer0Status();
  } else if (name === "memory") {
    loadMemoryPane();
    loadBriefAndSkills();
    loadGepaStatus();
    loadBiomimeticStatus();
    loadBiomimeticGraph();
  } else if (name === "plugins") {
    loadPlugins();
    loadSchedules();
    loadWatcher();
    loadForgeAudit();
  } else if (name === "browser") {
    loadBrowserLive();
  }
}

// ── Safe Markdown Renderer ────────────────────────────────────────────────────

function appendInline(parent, text) {
  const parts = String(text || "").split(/(`[^`]+`|\*\*[^*]+\*\*|https?:\/\/[^\s)]+)/g);
  for (const part of parts) {
    if (!part) continue;
    if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
      parent.append(node("code", "", part.slice(1, -1)));
    } else if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
      parent.append(node("strong", "", part.slice(2, -2)));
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
  const fenceRe = /```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g;
  let last = 0;
  let m;
  const pushPlain = (chunk) => {
    let ul = null;
    for (const line of chunk.split(/\r?\n/)) {
      const bullet = line.match(/^\s*[-*]\s+(.+)$/);
      if (bullet) {
        if (!ul) ul = node("ul");
        const li = node("li");
        appendInline(li, bullet[1]);
        ul.append(li);
      } else {
        if (ul) { container.append(ul); ul = null; }
        if (line.trim()) {
          const p = node("p");
          appendInline(p, line);
          container.append(p);
        }
      }
    }
    if (ul) container.append(ul);
  };
  while ((m = fenceRe.exec(raw)) !== null) {
    if (m.index > last) pushPlain(raw.slice(last, m.index));
    const card = node("div", "code-card");
    const head = node("div", "code-head");
    head.append(node("span", "", m[1] || "text"));
    const btn = node("button", "hud-btn ghost xs", "Copy");
    btn.type = "button";
    const code = m[2].replace(/\n$/, "");
    btn.addEventListener("click", () => {
      navigator.clipboard?.writeText(code).catch(() => {});
      btn.textContent = "Copied";
      setTimeout(() => { btn.textContent = "Copy"; }, 1100);
    });
    head.append(btn);
    card.append(head);
    const pre = node("pre");
    pre.textContent = code;
    card.append(pre);
    container.append(card);
    last = fenceRe.lastIndex;
  }
  if (last < raw.length) pushPlain(raw.slice(last));
  if (!container.childNodes.length) container.append(node("p", "", raw || "(empty response)"));
  return container;
}

// ── Models & Fleet ────────────────────────────────────────────────────────────

async function loadModels() {
  try {
    const [bData, sData] = await Promise.all([
      api("/api/models/backends"),
      api("/api/models/status").catch(() => ({})),
    ]);
    state.backends = Array.isArray(bData?.backends) ? bData.backends : [];
    state.routing = bData?.routing || null;
    state.loadedBackends = Array.isArray(sData?.loaded_backends) ? sData.loaded_backends : [];
    renderModels();
  } catch (err) {
    const list = $("#backend-list");
    if (list) list.replaceChildren(node("li", "muted", `Model load error: ${err.message}`));
  }
}

function renderModels() {
  const list = $("#backend-list");
  const select = $("#backend-select");
  const fleet = $("#fleet-grid");
  const prev = select ? select.value : "";
  if (select) select.replaceChildren(new Option("Auto Smart Cascade (Recommended)", ""));
  if (list) list.replaceChildren();
  if (fleet) fleet.replaceChildren();

  const sorted = [...state.backends].sort((a, b) => {
    const score = (x) => ((x.loaded || state.loadedBackends.includes(x.name)) ? 2 : (x.available ? 1 : 0));
    return score(b) - score(a) || String(a.name).localeCompare(String(b.name));
  });

  for (const b of sorted) {
    if (select) select.append(new Option(`${b.name}${b.available ? "" : " (offline)"}`, b.name));
    const isHot = Boolean(b.loaded || state.loadedBackends.includes(b.name));
    const role = roleTag(b.name);

    if (list) {
      const li = node("li", `model-item${prev === b.name ? " pinned" : ""}`);
      li.addEventListener("click", () => {
        if (!select) return;
        select.value = select.value === b.name ? "" : b.name;
        renderModels();
      });
      const top = node("div", "model-top");
      const nameWrap = node("span");
      nameWrap.append(node("span", `dot ${b.available ? "up" : ""}`.trim()));
      nameWrap.append(node("span", "", b.name));
      top.append(nameWrap);
      const badge = node("span", `badge ${isHot ? "hot" : b.available ? "ok" : "bad"}`, isHot ? "HOT" : b.available ? "READY" : "OFF");
      top.append(badge);
      li.append(top);
      if (role || b.model) {
        li.append(node("div", "muted mono", `${role ? role + " · " : ""}${b.model || ""}`));
      }
      list.append(li);
    }

    if (fleet) {
      const card = node("div", `fleet-card${isHot ? " hot" : ""}`);
      const top = node("div", "model-top");
      top.append(node("strong", "", b.name));
      top.append(node("span", `badge ${isHot ? "hot" : b.available ? "ok" : "bad"}`, isHot ? "RESIDENT" : b.available ? "READY" : "OFFLINE"));
      card.append(top);
      if (role) card.append(node("div", "meta", `Role: ${role}`));
      if (b.model) card.append(node("div", "meta", `Model: ${b.model}`));
      if (b.reason || b.degraded_reason) card.append(node("div", "meta", `Note: ${b.reason || b.degraded_reason}`));
      fleet.append(card);
    }
  }
  if (select && prev) select.value = prev;
  if (!sorted.length && list) list.append(node("li", "muted", "No backends reported."));
}

// ── Shared Step / X-Ray Run Renderer ──────────────────────────────────────────

function buildStepRow(step) {
  const row = node("div", `step-row ${step.status || "pending"}`);
  const head = node("div", "step-row-head");
  const icon = step.status === "done" ? "✓" : step.status === "failed" ? "✗" : step.status === "running" ? "⟳" : step.status === "awaiting_approval" ? "⚠" : "•";
  head.append(node("strong", "", `${icon} #${step.id} ${step.tool} — ${step.title || ""}`));
  const tags = node("span", "msg-tags");
  if (step.repair_attempted) tags.append(node("span", "badge warn", "REPAIRED"));
  if (step.diagnosis_id) tags.append(node("span", "badge warn", `CRITIC #${step.diagnosis_id}`));
  if (step.safety) tags.append(node("span", `badge ${step.safety === "dangerous" ? "bad" : step.safety === "caution" ? "warn" : "ok"}`, step.safety));
  if (step.duration_ms !== undefined && step.duration_ms !== null && step.duration_ms > 0) tags.append(node("span", "badge", fmtMs(step.duration_ms)));
  tags.append(node("span", `badge ${step.status === "done" ? "ok" : step.status === "failed" ? "bad" : step.status === "running" ? "hot" : ""}`, step.status));
  head.append(tags);
  row.append(head);

  const det = node("details");
  if (step.status === "failed" || step.status === "error" || step.status === "blocked" || step.error) det.open = true;
  det.append(node("summary", "", step.error || step.reason ? "Error / Block, arguments & output" : `Inspect arguments & output${step.duration_ms ? ` (${step.duration_ms} ms)` : ""}`));
  const body = { arguments: step.arguments || {} };
  if (step.error) body.error = step.error;
  if (step.reason) body.reason = step.reason;
  if (step.result !== undefined && step.result !== null) body.result = step.result;
  else if (step.output_preview) body.output_preview = step.output_preview;
  det.append(node("pre", "", prettyJson(body)));
  row.append(det);
  return row;
}

function unverifiedSoftware(item) {
  const tools = item?.run?.steps || [];
  return item && !item.livePending && item.outcome === "ok" &&
    ((/\buninstall\b/i.test(item.message) && tools.every(s => ["system.processes", "system.apps_installed", "system.apps_running"].includes(s.tool))) ||
    (/\binstalled\b/i.test(item.message) && !tools.length));
}

function renderXrayRun(container, run, opts = {}) {
  container.replaceChildren();
  const inbound = opts.inbound || null;
  const bb = (run && run.blackboard) || {};
  const xr = bb.xray || {};

  // Stage 1: Incoming Message / Goal
  const s1 = node("div", `xray-stage ${inbound ? "wa" : ""}`);
  const s1h = node("div", "xray-stage-head");
  s1h.append(node("span", "", inbound ? "1. WHATSAPP MESSAGE RECEIVED" : "1. INSTRUCTION RECEIVED"));
  s1h.append(node("span", "", fmtDateTime((inbound && inbound.sent_at) || (run && run.sent_at) || "")));
  s1.append(s1h);
  const s1Meta = [];
  if (run?.run_id) s1Meta.push(`Run: ${run.run_id}`);
  if (inbound?.sender_last4) s1Meta.push(`Sender: •••${inbound.sender_last4}`);
  if (inbound?.session_id || run?.session_id) s1Meta.push(`Session: ${inbound?.session_id || run?.session_id}`);
  if (inbound?.decision) s1Meta.push(`Decision: ${inbound.decision}`);
  if (s1Meta.length) s1.append(node("div", "muted mono", s1Meta.join(" · ")));
  s1.append(node("pre", "", (inbound && inbound.message) || (run && run.goal) || "(empty)"));
  container.append(s1);
  if (unverifiedSoftware(inbound)) {
    s1.append(node("pre", "badge bad", "UNVERIFIED · The recorded actions do not prove this software request. The original reply is preserved below."));
  }

  if (!run) {
    if (inbound) {
      const sReply = node("div", "xray-stage wa");
      const sh = node("div", "xray-stage-head");
      sh.append(node("span", "", inbound.livePending ? "2. AI PROCESSING LIVE…" : "2. DIRECT REPLY SENT (NO WORKLIST LINKED)"));
      sh.append(node("span", "", inbound.duration_ms ? fmtMs(inbound.duration_ms) : ""));
      sReply.append(sh);
      sReply.append(node("pre", "", inbound.reply || (inbound.livePending ? "Waiting for model router & orchestrator trace…" : "(no linked worklist run recorded)")));
      container.append(sReply);
    }
    return;
  }

  const chosenTools = new Set((run.steps || []).map((s) => s.tool).filter(Boolean));
  const plannedEv = (run.trace || []).find((ev) => ev.stage === "planned") || {};
  const planMs = Number(xr.plan_ms ?? plannedEv.plan_ms ?? 0);
  const toolMs = (run.steps || []).reduce((acc, s) => acc + Number(s.duration_ms || 0), 0);
  const totalMsRaw = (inbound && inbound.duration_ms) || (run.sent_at && run.replied_at ? new Date(run.replied_at) - new Date(run.sent_at) : 0);
  const totalMs = Math.max(0, Number(totalMsRaw || 0));

  // Stage 2: Model Router & Planning Decision (+ Tools Considered)
  const s2 = node("div", "xray-stage");
  const s2h = node("div", "xray-stage-head");
  s2h.append(node("span", "", "2. MODEL ROUTER & PLANNING"));
  s2h.append(node("span", "", `intent: ${run.intent || "—"} · src: ${xr.plan_source || "router"}`));
  s2.append(s2h);
  const kv = node("div", "xray-kv");
  [
    ["Backend", run.backend || "auto"],
    ["Model", run.model || "—"],
    ["Task Hint", xr.task_hint || "—"],
    ["Role", roleTag(run.backend) || "general"],
    ["Plan Time", planMs > 0 ? fmtMs(planMs) : "—"],
    ["Pass Mode", bb.direct_reply || xr.single_pass_reply ? "Single-Pass Reply" : "Plan + Execute/Synth"],
  ].forEach(([k, v]) => {
    const box = node("div", "xray-kv-box");
    box.append(node("div", "k", k));
    box.append(node("div", "v", String(v)));
    kv.append(box);
  });
  s2.append(kv);
  if (run.goal_summary) s2.append(node("div", "muted mono", `Plan Summary: ${run.goal_summary}`));

  const toolMenu = Array.isArray(xr.tool_menu) ? xr.tool_menu : [];
  if (toolMenu.length || chosenTools.size) {
    s2.append(node("div", "muted mono", `Tools Considered (${toolMenu.length || chosenTools.size}) · Green = Selected for Execution:`));
    const chips = node("div", "xray-chips");
    const renderedNames = new Set();
    toolMenu.forEach((t) => {
      const name = typeof t === "string" ? t : t.name;
      if (!name) return;
      renderedNames.add(name);
      const cls = chosenTools.has(name) ? "chosen" : (t.pinned ? "pinned" : "dynamic");
      const label = chosenTools.has(name) ? `✓ ${name}` : (t.pinned ? `● ${name}` : `◆ ${name}`);
      chips.append(node("span", `xray-chip ${cls}`, label));
    });
    chosenTools.forEach((name) => {
      if (!renderedNames.has(name)) chips.append(node("span", "xray-chip chosen", `✓ ${name}`));
    });
    s2.append(chips);
  }
  container.append(s2);

  // Show observable events while the planner is running.
  const s3 = node("div", "xray-stage think");
  const s3h = node("div", "xray-stage-head");
  s3h.append(node("span", "", "3. LIVE PLAN & PROGRESS"));
  s3h.append(node("span", "", run.status || "pending"));
  s3.append(s3h);
  const activity = (run.trace || []).filter(ev => ev.detail).map(ev =>
    fmtTime(ev.ts) + "  " + ev.detail + (ev.candidates?.length ? "\nCandidates: " + ev.candidates.join(", ") : ""));
  const actions = (run.steps || []).map(step => "[" + step.status + "] " + step.tool + " · " + step.title);
  const lines = [...activity, ...actions, ...(run.errors || [])];
  s3.append(node("pre", "", lines.join("\n") || (inbound?.livePending ? "Awaiting planner events…" : "No additional activity recorded.")));
  container.append(s3);

  // Stage 4: Context, Memory & Blackboard State
  const agents = (bb.agents_used?.length ? bb.agents_used : run.agents_used) || [];
  const hasBb = Boolean(
    xr.core_context_chars || xr.history_turns || xr.recalled_chars ||
    agents.length || (bb.found_files || []).length || (bb.notes || []).length || (bb.failed_approaches || []).length
  );
  if (hasBb) {
    const sBb = node("div", "xray-stage");
    const sBbh = node("div", "xray-stage-head");
    sBbh.append(node("span", "", "4. CONTEXT, MEMORY & BLACKBOARD"));
    sBbh.append(node("span", "", `${xr.history_turns || 0} hist · ${xr.core_context_chars || 0}c core · ${xr.recalled_chars || 0}c RAG`));
    sBb.append(sBbh);
    const lines = [];
    if (agents.length) lines.push(`Agents Used: ${agents.join(", ")}`);
    if ((bb.found_files || []).length) lines.push(`Found Files (${bb.found_files.length}): ${bb.found_files.slice(0, 6).join(", ")}`);
    if ((bb.failed_approaches || []).length) {
      lines.push(`Failed Approaches (${bb.failed_approaches.length}):`);
      bb.failed_approaches.slice(-4).forEach((f) => lines.push(`  ✗ ${f.tool || f.sig || "?"}: ${f.error || ""}`));
    }
    if ((bb.notes || []).length) {
      lines.push(`Blackboard Notes (${bb.notes.length}):`);
      bb.notes.slice(-4).forEach((n) => lines.push(`  • ${String(n).slice(0, 220)}`));
    }
    sBb.append(node("pre", "", lines.join("\n") || "Clean empty blackboard."));
    container.append(sBb);
  }

  // Stage 5: Latency Breakdown Bar
  if (totalMs > 0 || planMs > 0 || toolMs > 0) {
    const denom = Math.max(totalMs, planMs + toolMs, 1);
    const otherMs = Math.max(0, totalMs - planMs - toolMs);
    const sLat = node("div", "xray-stage");
    const sLath = node("div", "xray-stage-head");
    sLath.append(node("span", "", "5. LATENCY BREAKDOWN"));
    sLath.append(node("span", "", `E2E: ${fmtMs(totalMs || denom)}`));
    sLat.append(sLath);
    const bar = node("div", "xray-bar");
    const pSeg = node("div", "xray-bar-seg plan");
    pSeg.style.width = `${Math.round((planMs / denom) * 100)}%`;
    const tSeg = node("div", "xray-bar-seg tools");
    tSeg.style.width = `${Math.round((toolMs / denom) * 100)}%`;
    const oSeg = node("div", "xray-bar-seg other");
    oSeg.style.width = `${Math.round((otherMs / denom) * 100)}%`;
    bar.append(pSeg, tSeg, oSeg);
    sLat.append(bar);
    sLat.append(node("div", "muted mono", `Plan ${fmtMs(planMs)} (${Math.round((planMs / denom) * 100)}%)  ·  Tools ${fmtMs(toolMs)} (${Math.round((toolMs / denom) * 100)}%)  ·  Synth/Overhead ${fmtMs(otherMs)} (${Math.round((otherMs / denom) * 100)}%)`));
    container.append(sLat);
  }

  // Stage 6: Worklist Tool Steps
  const s4 = node("div", "xray-stage");
  const s4h = node("div", "xray-stage-head");
  s4h.append(node("span", "", `6. TOOLS & EXECUTION STEPS (${(run.steps || []).length})`));
  s4h.append(node("span", "", run.status || ""));
  s4.append(s4h);
  if (run.steps && run.steps.length) {
    const wrap = node("div", "worklist-box");
    run.steps.forEach((st) => wrap.append(buildStepRow(st)));
    s4.append(wrap);
  } else {
    s4.append(node("pre", "", inbound?.livePending ? "Waiting for tool events…" : "No tool steps invoked (direct answer from Core Context / model)."));
  }
  container.append(s4);

  // Stage 7: Chronological Trace (Repairs, Replans, Timings)
  if (run.trace && run.trace.length) {
    const s5 = node("div", "xray-stage");
    const s5h = node("div", "xray-stage-head");
    s5h.append(node("span", "", `7. LIVE CHRONOLOGICAL TRACE (${run.trace.length} events)`));
    s5.append(s5h);
    const lines = run.trace.map((ev) => {
      const parts = [fmtTime(ev.ts), `[${String(ev.stage || "").toUpperCase()}]`];
      if (ev.tool) parts.push(ev.tool);
      if (ev.from_tool && ev.to_tool) parts.push(`${ev.from_tool} -> ${ev.to_tool}`);
      if (ev.backend) parts.push(`via ${ev.backend}`);
      if (ev.model && ev.model !== ev.backend) parts.push(`(${ev.model})`);
      if (ev.step_count !== undefined) parts.push(`${ev.step_count} step(s)`);
      if (ev.plan_ms) parts.push(`(${fmtMs(ev.plan_ms)})`);
      if (ev.duration_ms) parts.push(`(${fmtMs(ev.duration_ms)})`);
      if (ev.error) parts.push(`ERR: ${ev.error}`);
      if (ev.reason) parts.push(`REASON: ${ev.reason}`);
      if (ev.added_steps) parts.push(`+${ev.added_steps} steps`);
      if (ev.goal_summary) parts.push(`→ ${ev.goal_summary}`);
      return parts.join(" ");
    });
    s5.append(node("pre", "", lines.join("\n")));
    container.append(s5);
  }

  if (inbound?.livePending && !run.final_answer) return;
  // Stage 8: Final Reply & Raw Debug JSON
  const s6 = node("div", `xray-stage ${run.status === "failed" ? "err" : "wa"}`);
  const s6h = node("div", "xray-stage-head");
  s6h.append(node("span", "", "8. FINAL REPLY & RAW DEBUG"));
  const right = node("span", "");
  right.style.display = "flex";
  right.style.gap = "8px";
  right.style.alignItems = "center";
  right.append(node("span", "", totalMs > 0 ? `E2E: ${fmtMs(totalMs)}` : fmtTime(run.replied_at)));
  const copyBtn = node("button", "xray-copy-btn", "COPY JSON");
  copyBtn.type = "button";
  copyBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(prettyJson({ inbound, run }));
      copyBtn.textContent = "COPIED";
      setTimeout(() => { copyBtn.textContent = "COPY JSON"; }, 1400);
    } catch { copyBtn.textContent = "FAILED"; }
  });
  right.append(copyBtn);
  s6h.append(right);
  s6.append(s6h);
  s6.append(node("pre", "", (inbound && inbound.reply) || run.final_answer || run.degraded_reason || "(empty)"));
  const rawDet = node("details");
  rawDet.append(node("summary", "", "Inspect Full Raw Run & Trace JSON"));
  rawDet.append(node("pre", "", prettyJson({ inbound, run })));
  s6.append(rawDet);
  container.append(s6);
}

// ── Chat Center ───────────────────────────────────────────────────────────────

function addChatBubble(role, text, meta = {}) {
  $("#empty-state")?.remove();
  const transcript = $("#transcript");
  const msg = node("div", `msg ${role}${meta.error ? " error" : ""}`);
  const head = node("div", "msg-head");
  head.append(node("strong", "", role === "user" ? "YOU" : "JARVIS ONE"));
  const tags = node("span", "msg-tags");
  if (meta.backend) tags.append(node("span", "badge hot", meta.backend));
  if (meta.model && meta.model !== meta.backend) tags.append(node("span", "badge", meta.model));
  if (meta.duration_ms) tags.append(node("span", "badge ok", fmtMs(meta.duration_ms)));
  if (meta.cache_n !== undefined && meta.cache_n !== null) tags.append(node("span", "badge", `KV ${meta.cache_n}`));
  if (meta.run_id && Array.isArray(meta.steps) && meta.steps.some((s) => s.tool === "file_op" && ["write", "edit"].includes(String(s.arguments?.action || "").toLowerCase()))) {
    const undoBtn = node("button", "hud-btn ghost xs", "Undo Edit");
    undoBtn.type = "button";
    undoBtn.addEventListener("click", async () => {
      undoBtn.disabled = true;
      try {
        const res = await api(`/api/agent/undo/${encodeURIComponent(meta.run_id)}`, { method: "POST", body: "{}" });
        undoBtn.textContent = res?.ok ? "Restored" : "No Snapshot";
      } catch {
        undoBtn.textContent = "Undo Failed";
      }
    });
    tags.append(undoBtn);
  }
  if (meta.sent_at) tags.append(node("span", "muted", fmtTime(meta.sent_at)));
  head.append(tags);
  msg.append(head);

  const bodySlot = node("div", "msg-body");
  bodySlot.append(buildRichContent(text));
  msg.append(bodySlot);

  if (meta.thinking) {
    const td = node("details", "thought-details");
    td.open = true;
    td.append(node("summary", "", "AI Thinking & Live Reasoning"));
    td.append(node("pre", "", meta.thinking));
    msg.append(td);
  }
  if (Array.isArray(meta.steps) && meta.steps.length) {
    const wb = node("div", "worklist-box");
    meta.steps.forEach((st) => wb.append(buildStepRow(st)));
    msg.append(wb);
  }
  if (meta.degraded_reason) {
    msg.append(node("div", "muted mono", `Degraded: ${meta.degraded_reason}`));
  }
  transcript.append(msg);
  transcript.scrollTop = transcript.scrollHeight;
  return { msg, bodySlot };
}

async function sendChat(text) {
  const message = String(text || "").trim();
  if (!message || state.busy) return;
  state.busy = true;
  const mode = $("#mode-select")?.value || "auto";
  const backend = $("#backend-select")?.value || null;
  const directChat = Boolean($("#direct-chat-toggle")?.checked);
  const planOnly = Boolean($("#plan-only-toggle")?.checked);
  const effort = $("#effort-select")?.value || "fast";
  const autoCaution = Boolean($("#auto-caution-toggle")?.checked);
  const t0 = performance.now();
  const sentAt = new Date().toISOString();

  addChatBubble("user", message, { sent_at: sentAt });
  const pending = addChatBubble("assistant", "Planning & selecting local model…", { backend: backend || "auto" });
  $("#cancel-live")?.classList.remove("hidden");
  setLiveStatus("Thinking…");
  setCoreState("thinking", "THINKING", "PLANNING", "CHANNEL: WEB", `MODEL: ${(backend || "AUTO").toUpperCase()}`, message, { in: "done", route: "active", think: "active" });

  try {
    const payload = {
      session_id: state.sessionId,
      message,
      mode,
      direct_chat: directChat,
      plan_only: planOnly,
      effort,
      backend: backend || undefined,
      auto_approve_caution: autoCaution,
      approved_dangerous: autoCaution,
    };

    let data = null;
    const liveThinking = [];
    if (mode === "auto" && !directChat && typeof fetch === "function") {
      try {
        const headers = { "Content-Type": "application/json" };
        if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
        const resp = await fetch("/api/chat/stream", { method: "POST", headers, body: JSON.stringify(payload) });
        if (resp.ok && resp.body) {
          const reader = resp.body.getReader();
          const decoder = new TextDecoder();
          let buf = "";
          let streamedText = "";
          const thinkBox = node("div", "thinking-box mono");
          const badgeBar = node("div", "worklist-box");
          pending.msg.append(thinkBox, badgeBar);
          const transcript = $("#transcript");
          const liveRows = new Map();
          while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buf += decoder.decode(value, { stream: true });
            const parts = buf.split("\n\n");
            buf = parts.pop() || "";
            for (const part of parts) {
              if (!part.startsWith("data: ")) continue;
              try {
                const ev = JSON.parse(part.slice(6));
                if (ev.type === "thinking") {
                  const tText = String(ev.text || "").trim();
                  if (tText) {
                    liveThinking.push(tText);
                    setLiveStatus(tText.slice(0, 70));
                    thinkBox.append(node("div", "think-line", `💭 ${tText}`));
                    setCoreState("thinking", "THINKING", `TURN ${ev.turn || 1}`, "CHANNEL: WEB", `MODEL: ${(backend || "AUTO").toUpperCase()}`, tText, { in: "done", route: "done", think: "active" });
                  }
                } else if (ev.type === "tool_start") {
                  const argsPreview = ev.arguments ? JSON.stringify(ev.arguments).slice(0, 100) : "";
                  setLiveStatus(`Running ${ev.tool}…`);
                  const row = node("div", "step-row running");
                  row.append(node("div", "step-row-head mono", `⏳ Running ${ev.tool}(${argsPreview})…`));
                  liveRows.set(ev.step || `${ev.tool}-${liveRows.size}`, row);
                  badgeBar.append(row);
                  setCoreState("thinking", "EXECUTING", ev.tool.toUpperCase(), "CHANNEL: WEB", `MODEL: ${(backend || "AUTO").toUpperCase()}`, `${ev.tool} ${argsPreview}`, { in: "done", route: "done", think: "done", exec: "active" });
                } else if (ev.type === "tool_done") {
                  const tag = ev.blocked ? "BLOCKED" : (ev.ok ? "DONE" : "ERROR");
                  const prev = ev.output_preview ? `\n${String(ev.output_preview).slice(0, 180)}` : "";
                  const row = liveRows.get(ev.step) || node("div", "step-row");
                  row.className = `step-row ${ev.blocked ? "blocked" : (ev.ok ? "done" : "error")}`;
                  row.replaceChildren(node("div", "step-row-head mono", `✓ ${ev.tool}: ${tag} (${ev.duration_ms} ms)`));
                  if (prev) row.append(node("pre", "", prev.trim()));
                  if (!row.parentNode) badgeBar.append(row);
                } else if (ev.type === "token") {
                  streamedText += ev.text || "";
                  pending.bodySlot.textContent = streamedText;
                  setCoreState("thinking", "STREAMING", "RESPONDING", "CHANNEL: WEB", `MODEL: ${(backend || "AUTO").toUpperCase()}`, streamedText.slice(-140), { in: "done", route: "done", think: "done", exec: "done", out: "active" });
                } else if (ev.type === "done") {
                  data = ev;
                }
                if (transcript) transcript.scrollTop = transcript.scrollHeight;
              } catch {}
            }
          }
        }
      } catch {}
    }
    if (!data) {
      data = await api("/api/chat", { method: "POST", body: JSON.stringify(payload) });
    }
    pending.msg.remove();
    const elapsed = Math.round(performance.now() - t0);
    if (data.run_id) state.activeRunId = data.run_id;
    addChatBubble("assistant", data.response || data.final_answer || "(empty response)", {
      run_id: data.run_id,
      backend: data.backend,
      model: data.model,
      duration_ms: elapsed,
      cache_n: data.timings?.llm_cache_n,
      sent_at: data.replied_at || new Date().toISOString(),
      steps: (Array.isArray(data.trace) && data.trace.length ? data.trace : data.steps) || [],
      thinking: data.thinking || liveThinking.join("\n"),
      degraded_reason: data.degraded_reason || "",
      error: data.available === false,
    });
    if (data.status === "awaiting_approval" && data.run_id && data.pending_step) {
      showApprovalBanner(data.run_id, data.pending_step, message);
    } else {
      setCoreState("idle", "COMPLETE", "STANDBY", "CHANNEL: WEB", `MODEL: ${String(data.backend || "auto").toUpperCase()}`, (data.response || "").slice(0, 180), { in: "done", route: "done", think: "done", exec: data.steps?.length ? "done" : "", out: "done" });
    }
    if ($("#tts-toggle")?.checked && data.response) {
      api("/api/tts/speak", { method: "POST", body: JSON.stringify({ text: String(data.response).slice(0, 500) }) }).catch(() => {});
    }
    loadRuns();
    loadEventsRecent();
  } catch (err) {
    pending.msg.remove();
    addChatBubble("assistant", `Error: ${err.message}`, { error: true, sent_at: new Date().toISOString() });
    setCoreState("error", "ERROR", "FAULT", "CHANNEL: WEB", undefined, err.message);
  } finally {
    state.busy = false;
    $("#cancel-live")?.classList.add("hidden");
    setLiveStatus("Idle");
  }
}

// ── WhatsApp Live Inbox & X-Ray Trace ─────────────────────────────────────────

async function loadWhatsAppStatus() {
  try {
    const s = await api("/api/whatsapp/status");
    const pill = $("#wa-conn-pill");
    if (pill) {
      const ok = Boolean(s?.enabled && s?.available && s?.connected);
      pill.textContent = ok ? "ONLINE" : !s?.enabled ? "DISABLED" : s?.bridge?.circuit_open ? "RECONNECT PAUSED" : s?.connected ? "PAUSED" : s?.reachable ? "DISCONNECTED" : "BRIDGE WAIT";
      pill.className = `state-pill ${ok ? "ok" : s?.enabled ? "warn" : "bad"}`;
    }
    if ($("#wa-bridge-url")) $("#wa-bridge-url").textContent = s?.bridge_url || "—";
    if ($("#wa-allow-count")) $("#wa-allow-count").textContent = String(s?.allow_from_count ?? (Array.isArray(s?.allow_from) ? s.allow_from.length : "—"));
    if ($("#wa-mode")) $("#wa-mode").textContent = s?.owner_full_control ? "OWNER FULL PC" : s?.auto_agent ? "AUTO AGENT" : "SAFE";
  } catch {
    if ($("#wa-conn-pill")) $("#wa-conn-pill").textContent = "OFFLINE";
  }
}

function waKey(item) {
  if (item?.run_id) return "run|" + item.run_id;
  return (item.session_id || item.sender_last4 || "live") + "|" + (item.sent_at || item.timestamp) + "|" + String(item.message || "").slice(0, 24);
}

function updateWaRun(type, payload, timestamp) {
  if (!payload.run_id) return;
  const items = [...state.waLivePending.values()];
  const item = items.find(row => row.run_id === payload.run_id) ||
    items.find(row => !row.run_id && row.session_id === payload.session_id);
  if (!item) return;
  item.run_id = payload.run_id;
  const run = item.run ||= { steps: [], trace: [], status: "planning" };
  if (["agent.plan", "agent.done", "agent.thinking"].includes(type)) Object.assign(run, payload);
  if (payload.step) {
    const index = run.steps.findIndex(step => step.id === payload.step.id);
    if (index < 0) run.steps.push(payload.step);
    else run.steps[index] = payload.step;
  }
  if (type === "agent.step_start") run.status = "running";
  if (type === "agent.awaiting_approval") run.status = "awaiting_approval";
  if (type === "agent.progress") {
    run.status = payload.stage;
    run.trace.push(payload);
  } else if (!payload.trace) {
    run.trace.push({ ts: timestamp || new Date().toISOString(), stage: type.slice(6),
      tool: payload.step?.tool, duration_ms: payload.step?.duration_ms, reason: payload.reason });
  }
  renderWhatsAppList();
}

async function loadWhatsAppTrace() {
  const revision = ++state.waRevision;
  try {
    const data = await api("/api/whatsapp/trace?limit=40");
    if (revision !== state.waRevision) return;
    state.waTrace = Array.isArray(data?.items) ? data.items : [];
    if (Array.isArray(data.pending)) {
      const pending = new Map();
      for (const row of data.pending) {
        const key = waKey(row);
        const current = state.waLivePending.get(key);
        pending.set(key, current?.run ? current : row);
      }
      state.waLivePending = pending;
    }
    for (const row of state.waTrace) {
      state.waLivePending.delete(waKey(row));
      // Also drop legacy pending row keyed by session_id+sent_at once finished row arrives
      for (const [pk, pv] of state.waLivePending.entries()) {
        if (pv.session_id === row.session_id && pv.sent_at && row.sent_at && pv.sent_at === row.sent_at) {
          state.waLivePending.delete(pk);
        }
      }
    }
    renderWhatsAppList();
  } catch { /* ignore when unauth */ }
}

function renderWhatsAppList() {
  const list = $("#wa-chat-list");
  if (!list) return;
  list.replaceChildren();

  const merged = [];
  for (const p of [...state.waLivePending.values()].reverse()) {
    merged.push({ ...p, livePending: true });
  }
  for (const item of state.waTrace) merged.push(item);

  if (!merged.length) {
    $("#xray-status").textContent = "IDLE";
    $("#xray-run-id").textContent = "Waiting for WhatsApp";
    $("#wa-xray-body").replaceChildren();
    list.append(node("li", "muted", "No WhatsApp exchanges yet. Send a message to your JARVIS WhatsApp number to watch the live trace."));
    return;
  }

  const selected = merged.find(item => waKey(item) === state.selectedWaKey) || merged[0];
  if (selected === merged[0]) state.selectedWaKey = null;
  merged.forEach((item, idx) => {
    const li = node("li", `wa-item${item === selected ? " selected" : ""}${item.livePending ? " live-pending" : ""}`);
    li.addEventListener("click", () => {
      state.selectedWaKey = idx ? waKey(item) : null;
      renderWhatsAppList();
    });

    const top = node("div", "wa-top");
    top.append(node("strong", "", `WA •••${item.sender_last4 || "????"}`));
    top.append(node("span", "muted", fmtTime(item.sent_at || item.timestamp)));
    li.append(top);
    li.append(node("div", "wa-msg", item.message || "(empty)"));
    li.append(node("div", "wa-reply", item.livePending ? "⟳ Processing with AI…" : (item.reply || "")));

    const foot = node("div", "wa-foot");
    if (item.livePending) foot.append(node("span", "badge warn", "IN PROGRESS"));
    if (item.run?.backend) foot.append(node("span", "badge hot", item.run.backend));
    if (item.run?.steps?.length) foot.append(node("span", "badge", `${item.run.steps.length} steps`));
    if (item.duration_ms) foot.append(node("span", "badge ok", fmtMs(item.duration_ms)));
    if (item.decision && !item.livePending) foot.append(node("span", "badge", item.decision));
    li.append(foot);
    list.append(li);
  });

  $("#xray-run-id").textContent = selected.run_id ? "RUN " + selected.run_id :
    selected.livePending ? "LIVE INBOUND" : "DIRECT CHAT";
  const pill = $("#xray-status");
  const status = unverifiedSoftware(selected) ? "unverified" : selected.run?.status || (selected.livePending ? "processing" : selected.outcome || selected.decision);
  pill.textContent = String(status || "—").toUpperCase();
  pill.className = "state-pill " + (["failed", "error", "unverified"].includes(status) ? "bad" : selected.livePending ? "warn" : "ok");
  const panel = $("#wa-xray-body");
  const key = waKey(selected);
  const scroll = panel.dataset.key === key ? panel.scrollTop : 0;
  const expanded = panel.dataset.key === key
    ? Array.from(panel.querySelectorAll("details"), el => el.open) : [];
  panel.dataset.key = key;
  renderXrayRun(panel, selected.run || null, { inbound: selected });
  panel.querySelectorAll("details").forEach((el, i) => { el.open = !!expanded[i]; });
  panel.scrollTop = scroll;
}

// ── Worklist Runs ─────────────────────────────────────────────────────────────

async function loadRuns() {
  try {
    const data = await api("/api/agent/runs?limit=40");
    state.runs = Array.isArray(data?.runs) ? data.runs : [];
    renderRuns();
  } catch { /* ignore */ }
}

function renderRuns() {
  const list = $("#runs-list");
  if (!list) return;
  list.replaceChildren();
  if (!state.runs.length) {
    list.append(node("li", "muted", "No worklist runs recorded yet."));
    return;
  }
  const activeCount = state.runs.filter((r) => r.status === "running" || r.status === "awaiting_approval").length;
  const badge = $("#badge-runs");
  if (badge) {
    badge.textContent = String(activeCount);
    badge.classList.toggle("hidden", activeCount === 0);
  }
  for (const run of state.runs) {
    const li = node("li", `wa-item${run.run_id === state.selectedRunId ? " selected" : ""}`);
    li.addEventListener("click", () => {
      state.selectedRunId = run.run_id;
      renderRuns();
      inspectRun(run);
    });
    const top = node("div", "wa-top");
    top.append(node("strong", "", `${run.run_id} · ${run.intent}`));
    top.append(node("span", `badge ${run.status === "completed" ? "ok" : run.status === "failed" ? "bad" : run.status === "awaiting_approval" ? "warn" : "hot"}`, run.status));
    li.append(top);
    li.append(node("div", "wa-msg", run.goal || run.goal_summary || ""));
    const foot = node("div", "wa-foot");
    if (run.backend) foot.append(node("span", "badge hot", run.backend));
    foot.append(node("span", "badge", `${(run.steps || []).length} steps`));
    foot.append(node("span", "muted", fmtTime(run.sent_at)));
    li.append(foot);
    list.append(li);
  }
}

function inspectRun(run) {
  const acts = $("#run-inspector-actions");
  if (acts) {
    acts.replaceChildren();
    if (run.status === "awaiting_approval") {
      const y = node("button", "hud-btn warn xs", "YES (y)");
      y.addEventListener("click", () => api("/api/agent/approve", { method: "POST", body: JSON.stringify({ run_id: run.run_id, approved: true }) }).then(loadRuns));
      const n = node("button", "hud-btn ghost xs", "NO (N)");
      n.addEventListener("click", () => api("/api/agent/approve", { method: "POST", body: JSON.stringify({ run_id: run.run_id, approved: false }) }).then(loadRuns));
      acts.append(y, n);
    } else if (run.status === "running") {
      const c = node("button", "hud-btn danger xs", "Cancel");
      c.addEventListener("click", () => api("/api/agent/cancel", { method: "POST", body: JSON.stringify({ run_id: run.run_id }) }).then(loadRuns));
      acts.append(c);
    } else {
      const r = node("button", "hud-btn ghost xs", "Resume");
      r.addEventListener("click", () => api("/api/agent/resume", { method: "POST", body: JSON.stringify({ run_id: run.run_id }) }).then(loadRuns).catch((e) => showAlert(e.message)));
      acts.append(r);
    }
  }
  renderXrayRun($("#run-xray-body"), run);
}

// ── Live Event Stream ─────────────────────────────────────────────────────────

function pushLiveEvent(ev) {
  state.events.unshift(ev);
  if (state.events.length > 150) state.events.length = 150;
  renderEventStream();
}

function summarizeEvent(ev) {
  const t = String(ev.type || "");
  const p = ev.payload || ev.data || {};
  if (t === "whatsapp.received") return `Inbound from •••${p.sender_last4 || "????"}: ${p.message || ""}`;
  if (t === "whatsapp.inbound") return `Replied (${p.decision || p.outcome}${p.duration_ms ? ", " + fmtMs(p.duration_ms) : ""}): ${p.reply || p.message || ""}`;
  if (t === "whatsapp.bridge_degraded") return `BRIDGE DOWN (${p.down_seconds || "?"}s): ${p.error || p.bridge_url || ""}`;
  if (t === "whatsapp.bridge_recovered") return `BRIDGE RECOVERED: ${p.bridge_url || ""}`;
  if (t === "agent.received") return `Run ${p.run_id || ""}: ${p.goal || ""}`;
  if (t === "agent.thinking") return `Model ${p.backend || "auto"} (${fmtMs(p.plan_ms)}) -> ${p.intent} (${p.step_count || 0} steps)${p.thinking ? "\n" + p.thinking : ""}`;
  if (t === "agent.step_start") return `Executing #${p.step?.id || ""} ${p.step?.tool || ""}: ${JSON.stringify(p.step?.arguments || {})}`.slice(0, 200);
  if (t === "agent.step_repair") return `REPAIR #${p.step_id}: ${p.from_tool} -> ${p.to_tool} (${p.reason || ""})`;
  if (t === "agent.replan") return `REPLAN +${p.added_steps} steps (${(p.tools || []).join(", ")})`;
  if (t === "agent.step_done") return `#${p.step?.id || ""} ${p.step?.tool || ""} [${p.step?.status}] ${p.step?.duration_ms ? fmtMs(p.step.duration_ms) : ""}${p.step?.error ? " — " + p.step.error : ""}`;
  if (t === "agent.awaiting_approval") return `Delete confirmation [y/N] needed for ${p.step?.tool || "step"}`;
  if (t === "agent.done") return `Completed run ${p.run_id || ""} [${p.status || ""}] via ${p.backend || "auto"}`;
  if (t === "system.metrics") {
    const cpu = p.cpu_percent ?? p.cpu?.percent;
    const ram = p.memory_percent ?? p.memory?.percent;
    const disk = p.disk_percent ?? p.disk?.percent;
    const parts = [];
    if (cpu !== undefined && cpu !== null) parts.push(`CPU ${Number(cpu).toFixed(0)}%`);
    if (ram !== undefined && ram !== null) parts.push(`RAM ${Number(ram).toFixed(0)}%`);
    if (disk !== undefined && disk !== null) parts.push(`Disk ${Number(disk).toFixed(0)}%`);
    if (parts.length) return parts.join(" · ");
  }
  return prettyJson(p, 200);
}

function renderEventStream() {
  const list = $("#event-stream-list");
  if (!list) return;
  const filter = $("#event-filter")?.value || "";
  const items = filter ? state.events.filter((e) => String(e.type || "").startsWith(filter)) : state.events;
  list.replaceChildren();
  if (!items.length) {
    list.append(node("li", "muted", "No events yet."));
    return;
  }
  for (const ev of items.slice(0, 60)) {
    const t = String(ev.type || "");
    const cls = t.startsWith("whatsapp.") ? "wa" : (t.includes("thinking") || t.includes("repair") || t.includes("awaiting")) ? "think" : (t.includes("alert") || t.includes("fail") || t.includes("kill")) ? "err" : "step";
    const li = node("li", `ev-item ${cls}`);
    const top = node("div", "ev-top");
    top.append(node("span", "ev-type", t));
    top.append(node("span", "ev-time", fmtTime(ev.timestamp)));
    li.append(top);
    li.append(node("div", "ev-body", summarizeEvent(ev)));
    li.addEventListener("click", () => {
      const p = ev.payload || ev.data || {};
      if (t.startsWith("whatsapp.")) switchView("whatsapp");
      else if (p.run_id) {
        switchView("worklists");
        state.selectedRunId = p.run_id;
        loadRuns();
      }
    });
    list.append(li);
  }
}

async function loadEventsRecent() {
  try {
    const data = await api("/api/events/recent?limit=80");
    state.events = Array.isArray(data?.events) ? data.events : [];
    renderEventStream();
  } catch { /* ignore */ }
}

// ── System Telemetry, Disks, Processes & Audit ────────────────────────────────

async function loadSystemTelemetry() {
  try {
    const [status, health, info, sysStatus, disks, gpu, sec, sched] = await Promise.all([
      api("/api/status").catch(() => null),
      api("/api/health").catch(() => null),
      api("/api/system/info").catch(() => null),
      api("/api/system/status").catch(() => null),
      api("/api/system/disks").catch(() => null),
      api("/api/system/gpu").catch(() => null),
      api("/api/security/status", { method: "POST", body: JSON.stringify({ probe: false }) }).catch(() => null),
      api("/api/schedules").catch(() => null),
    ]);

    const cpuPct = info?.cpu?.percent;
    const ramPct = info?.memory?.percent;
    const modLabel = status?.modules && typeof status.modules === "object"
      ? `${status.modules.loaded ?? "?"}/${status.modules.total ?? "?"}`
      : String(status?.modules ?? "—");
    const gpuOk = Boolean(health?.gpu_offload_supported ?? status?.gpu_offload_supported);
    const chips = [];
    if (status) {
      chips.push({ text: status.integrated ? `KERNEL ${modLabel}` : "KERNEL PARTIAL", tone: status.integrated ? "ok" : "warn" });
      chips.push({ text: gpuOk ? "GPU VULKAN" : "CPU", tone: gpuOk ? "info" : "warn" });
    }
    if (cpuPct !== undefined) {
      chips.push({ text: `CPU ${Math.round(cpuPct)}%`, tone: cpuPct > 85 ? "bad" : "" });
      if ($("#tile-cpu")) $("#tile-cpu").textContent = `${Math.round(cpuPct)}%`;
      if ($("#nav-cpu")) $("#nav-cpu").textContent = `${Math.round(cpuPct)}%`;
      if ($("#nav-cpu-bar")) $("#nav-cpu-bar").style.width = `${Math.min(100, cpuPct)}%`;
      if ($("#meter-cpu-val")) $("#meter-cpu-val").textContent = `${Number(cpuPct).toFixed(1)}%`;
      if ($("#meter-cpu-bar")) $("#meter-cpu-bar").style.width = `${Math.min(100, cpuPct)}%`;
    }
    if (ramPct !== undefined) {
      chips.push({ text: `RAM ${Math.round(ramPct)}%`, tone: ramPct > 88 ? "bad" : "" });
      if ($("#tile-ram")) $("#tile-ram").textContent = `${Math.round(ramPct)}%`;
      if ($("#nav-ram")) $("#nav-ram").textContent = `${Math.round(ramPct)}%`;
      if ($("#nav-ram-bar")) $("#nav-ram-bar").style.width = `${Math.min(100, ramPct)}%`;
      if ($("#meter-ram-val")) $("#meter-ram-val").textContent = `${Number(ramPct).toFixed(1)}%`;
      if ($("#meter-ram-bar")) $("#meter-ram-bar").style.width = `${Math.min(100, ramPct)}%`;
    }
    if (sysStatus) {
      const fullPc = Boolean(sysStatus.full_pc_access);
      chips.push({ text: fullPc ? "FULL PC" : "CONFINED", tone: fullPc ? "ok" : "warn" });
      if ($("#tile-access")) $("#tile-access").textContent = fullPc ? "FULL PC" : "CONFINED";
      if ($("#rt-fullpc")) $("#rt-fullpc").textContent = `${fullPc ? "UNRESTRICTED" : "CONFINED"} · del=${sysStatus.require_delete_approval ? "y/N" : "auto"}`;
    }
    if (gpu && $("#tile-gpu")) {
      const gname = gpu.gpus?.[0]?.name || (gpuOk ? "Vulkan Ready" : "CPU");
      $("#tile-gpu").textContent = String(gname).replace("AMD Radeon(TM) ", "").slice(0, 18);
      if ($("#rt-gpu")) $("#rt-gpu").textContent = String(gname);
    }

    const hc = $("#health-chips");
    if (hc) {
      hc.replaceChildren();
      chips.forEach((c) => hc.append(node("span", `hud-chip ${c.tone || ""}`.trim(), c.text)));
    }

    const memHealth = status?.memory_health || health?.memory || null;
    if ($("#rt-gateway")) $("#rt-gateway").textContent = status ? "Online" : "—";
    if ($("#rt-kernel")) $("#rt-kernel").textContent = modLabel;
    if ($("#rt-plugins")) $("#rt-plugins").textContent = `${health?.proactive_plugins ?? status?.proactive_plugins ?? "—"} proactive`;
    if ($("#rt-memory")) $("#rt-memory").textContent = memHealth ? `SQLite+Vec (${memHealth.stats?.stored ?? 0} stored)` : "—";
    if ($("#rt-os")) $("#rt-os").textContent = typeof info?.os === "string"
      ? `${info.os} ${info.os_release || ""}`.trim()
      : (info?.os?.system ? `${info.os.system} ${info.os.release || ""}`.trim() : "—");
    if ($("#rt-cpu")) {
      const cores = info?.cpu?.logical ?? info?.cpu?.count_logical ?? "?";
      const pct = Math.round(Number(info?.cpu?.percent ?? 0));
      $("#rt-cpu").textContent = `${cores} threads @ ${pct}%`;
    }
    if ($("#rt-ram")) $("#rt-ram").textContent = info?.memory ? `${fmtBytes(info.memory.used)} / ${fmtBytes(info.memory.total)}` : "—";
    if ($("#rt-schedules")) $("#rt-schedules").textContent = sched?.jobs ? `${sched.jobs.length} jobs` : "—";
    if ($("#rt-automation")) $("#rt-automation").textContent = sysStatus?.enabled ? "Direct Exec Enabled" : "Disabled";
    if ($("#rt-security")) $("#rt-security").textContent = sec ? (sec.require_approval ? "Burp Gated" : "Open") : "—";
    const upSec = info?.uptime_seconds ?? status?.uptime_seconds;
    if ($("#footer-uptime") && upSec !== undefined) $("#footer-uptime").textContent = `UP ${fmtUptime(upSec)}`;

    const dg = $("#disks-grid");
    if (dg && Array.isArray(disks?.disks)) {
      dg.replaceChildren();
      for (const d of disks.disks) {
        const card = node("div", "disk-card");
        card.append(node("strong", "", `${d.mountpoint || d.device} (${d.percent ?? "?"}%)`));
        card.append(node("div", "muted", `${fmtBytes(d.used)} / ${fmtBytes(d.total)}`));
        const track = node("div", "meter-track");
        const fill = node("div", "meter-fill");
        fill.style.width = `${Math.min(100, Number(d.percent || 0))}%`;
        track.append(fill);
        card.append(track);
        dg.append(card);
      }
    }
  } catch { /* ignore */ }
}

async function loadProcesses() {
  try {
    const data = await api("/api/system/processes?limit=40&sort=cpu");
    state.processes = Array.isArray(data?.processes) ? data.processes : [];
    renderProcesses();
  } catch { /* ignore */ }
}

function renderProcesses() {
  const tbody = $("#proc-tbody");
  if (!tbody) return;
  const q = ($("#proc-filter")?.value || "").trim().toLowerCase();
  const rows = q ? state.processes.filter((p) => String(p.name || "").toLowerCase().includes(q)) : state.processes;
  tbody.replaceChildren();
  for (const p of rows.slice(0, 40)) {
    const tr = node("tr");
    tr.append(node("td", "", String(p.pid ?? "")));
    tr.append(node("td", "", String(p.name || "")));
    tr.append(node("td", "", `${Number(p.cpu_percent || 0).toFixed(1)}%`));
    tr.append(node("td", "", p.memory_rss ? fmtBytes(p.memory_rss) : `${Number(p.memory_percent || 0).toFixed(1)}%`));
    const tdAct = node("td");
    const killBtn = node("button", "hud-btn danger xs", "Kill");
    killBtn.type = "button";
    killBtn.addEventListener("click", async () => {
      if (!confirm(`Terminate process ${p.name || "process"} (PID ${p.pid})?`)) return;
      try {
        const res = await api("/api/system/terminate", {
          method: "POST",
          body: JSON.stringify({ pid: Number(p.pid), force: false, approved: true }),
        });
        if (res && res.ok === false && res.reason) showAlert(`Terminate failed: ${res.reason}`);
        loadProcesses();
      } catch (err) {
        showAlert(`Terminate failed: ${err.message}`);
      }
    });
    tdAct.append(killBtn);
    tr.append(tdAct);
    tbody.append(tr);
  }
}

async function loadAudit() {
  const list = $("#audit-list");
  if (!list) return;
  try {
    const data = await api("/api/audit/recent?limit=60");
    list.replaceChildren();
    const execRows = Array.isArray(data?.execution) ? data.execution : [];
    const sysRows = Array.isArray(data?.system) ? data.system : [];
    for (const r of execRows) {
      const li = node("li", `ev-item ${r.status === "failed" ? "err" : "step"}`);
      const top = node("div", "ev-top");
      top.append(node("span", "ev-type", `[EXEC] ${r.tool} (${r.status})`));
      top.append(node("span", "ev-time", fmtTime(r.created_at)));
      li.append(top);
      li.append(node("div", "ev-body", `run=${r.run_id} #${r.step_id} ${fmtMs(r.duration_ms)}${r.error ? " · " + r.error : ""}`));
      list.append(li);
    }
    for (const r of sysRows) {
      const li = node("li", `ev-item ${r.outcome === "blocked" || r.outcome === "error" ? "err" : "wa"}`);
      const top = node("div", "ev-top");
      top.append(node("span", "ev-type", `[SYS] ${r.action || r.decision || "op"} (${r.outcome || ""})`));
      top.append(node("span", "ev-time", fmtTime(r.timestamp)));
      li.append(top);
      li.append(node("div", "ev-body", `${r.decision || ""} ${r.detail || JSON.stringify(r.params || {})}`.slice(0, 180)));
      list.append(li);
    }
    if (!execRows.length && !sysRows.length) list.append(node("li", "muted", "No audit records yet."));
  } catch (err) {
    list.replaceChildren(node("li", "muted", `Audit error: ${err.message}`));
  }
}

// ── Memory Brain ──────────────────────────────────────────────────────────────

async function loadMemoryPane() {
  const body = $("#memory-pane-body");
  if (!body) return;
  try {
    const data = await api("/api/memory/facts");
    const facts = Array.isArray(data?.facts) ? data.facts : [];
    const history = Array.isArray(data?.history) ? data.history : [];
    const procedures = Array.isArray(data?.procedures) ? data.procedures : [];
    const reflexions = Array.isArray(data?.reflexions) ? data.reflexions : [];
    const hints = Array.isArray(data?.learned_hints) ? data.learned_hints : (Array.isArray(data?.hints) ? data.hints : []);
    body.replaceChildren();

    body.append(node("div", "subhead", `SEMANTIC FACTS (${facts.length})`));
    if (!facts.length) {
      body.append(node("div", "muted", "No structured semantic facts saved yet."));
    } else {
      for (const f of facts) {
        const row = node("div", "fact-row");
        row.append(node("span", "", `[${f.category}] ${f.key} = ${f.value}`));
        const del = node("button", "hud-btn ghost xs", "Delete");
        del.addEventListener("click", async () => {
          await api(`/api/memory/facts/${encodeURIComponent(f.category)}/${encodeURIComponent(f.key)}`, { method: "DELETE" });
          loadMemoryPane();
        });
        row.append(del);
        body.append(row);
      }
    }

    if (history.length) {
      body.append(node("div", "subhead", `FACT HISTORY (${history.length})`));
      for (const h of history.slice(0, 20)) {
        const row = node("div", "fact-row");
        const stamp = h.superseded_at ? `superseded ${fmtTime(h.superseded_at)}` : (h.valid_from ? `from ${fmtTime(h.valid_from)}` : "history");
        row.append(node("span", "muted", `[${h.category}] ${h.key} = ${h.value} (${stamp})`));
        body.append(row);
      }
    }

    if (procedures.length) {
      body.append(node("div", "subhead", `PROCEDURAL PLAYBOOKS (${procedures.length})`));
      for (const p of procedures.slice(0, 15)) {
        const row = node("div", "fact-row");
        row.append(node("span", "", `${p.name || p.trigger}: ${p.description || (p.tool_chain || []).join(" -> ")}`));
        body.append(row);
      }
    }
    if (reflexions.length) {
      body.append(node("div", "subhead", `REFLEXION LESSONS (${reflexions.length})`));
      for (const r of reflexions.slice(0, 15)) {
        const row = node("div", "fact-row");
        row.append(node("span", "", `[${r.tool || "tool"}] ${r.lesson || r.error || ""}`));
        body.append(row);
      }
    }
    if (hints.length) {
      body.append(node("div", "subhead", `LEARNED HINTS (${hints.length})`));
      for (const h of hints.slice(0, 10)) {
        const row = node("div", "fact-row");
        row.append(node("span", "", typeof h === "string" ? h : JSON.stringify(h)));
        body.append(row);
      }
    }
  } catch (err) {
    body.replaceChildren(node("div", "muted", `Memory error: ${err.message}`));
  }
}

// ── Plugins, MCP, Schedules & Watcher ─────────────────────────────────────────

async function loadLayer0Status() {
  const box = $("#layer0-status-box");
  if (!box) return;
  try {
    const d = await api("/api/layer0/status");
    const cg = d.code_graph || {};
    const be = d.pc_search_backends || {};
    const win = d.ambient?.window?.process || d.ambient?.window?.title || "—";
    const br = d.ambient?.git?.branch || "—";
    box.textContent = `AST Graph: ${cg.files ?? 0} files / ${cg.symbols ?? 0} symbols / ${cg.calls ?? 0} calls\nFile Search: ${be.file_search_engine || "—"} | Code Engine: ${be.code_graph_engine || "—"}\nAmbient: ${win} | Git: ${br} | Skills: ${d.skills_count ?? 0}`;
  } catch (err) {
    box.textContent = `Layer 0 unavailable: ${err.message}`;
  }
}

async function loadBiomimeticStatus() {
  const box = $("#bio-status-box");
  if (!box) return;
  try {
    const [bio, har, card] = await Promise.all([
      api("/api/biomimetic/status"),
      api("/api/harness/status").catch(() => null),
      api("/api/metacognition/scorecard").catch(() => null),
    ]);
    const net = bio?.active_by_network || {};
    const cfg = har?.active || {};
    const errs = Object.entries(har?.critic?.counts_by_class || {}).map(([k, v]) => `${k}:${v}`).join(", ") || "none";
    const scLine = card
      ? `\nScorecard: pass=${(Number(card.first_try_pass_rate || 0) * 100).toFixed(0)}% retries=${Number(card.avg_retries_per_task || 0).toFixed(2)} skills=${(Number(card.learned_skill_hit_rate || 0) * 100).toFixed(0)}% cite=${(Number(card.external_citation_usage || 0) * 100).toFixed(0)}% p50=${card.e2e_latency_p50_ms ?? 0}ms locked=${card.immutable_paths_locked ?? 0}`
      : "";
    box.textContent = `Nets: world=${net.world ?? 0} exp=${net.experience ?? 0} obs=${net.observation ?? 0} opn=${net.opinion ?? 0}\nEdges: ${bio?.edges_total ?? 0} | Triples: ${bio?.triples_active ?? 0} | Superseded: ${bio?.superseded_total ?? 0} | Gate: ${bio?.gate_threshold ?? 0.25}\nHarness: v=${cfg.vector_w ?? 0.55} bm25=${cfg.bm25_w ?? 0.25} g=${cfg.graph_w ?? 0.2} (k=${cfg.top_k ?? 8}) score=${Number(cfg.score || 0).toFixed(3)}\nCritic: ${errs}${scLine}`;
  } catch (err) {
    box.textContent = `Biomimetic error: ${err.message}`;
  }
}

const BIO_NET_COLORS = {
  world: "#38e8ff",
  experience: "#34d399",
  observation: "#fbbf24",
  opinion: "#c084fc",
};

const bioGraphState = {
  nodes: [],
  edges: [],
  selectedId: null,
  hoverId: null,
  bound: false,
};

function layoutBioGraph(nodes, edges, w, h) {
  const cx = w / 2;
  const cy = h / 2;
  const count = nodes.length;
  const byId = new Map();
  const positioned = nodes.map((n, i) => {
    const angle = (2 * Math.PI * i) / Math.max(1, count);
    const radius = Math.min(w, h) * (0.28 + 0.08 * ((i % 3) - 1));
    const p = {
      ...n,
      x: cx + Math.cos(angle) * radius,
      y: cy + Math.sin(angle) * radius,
      vx: 0,
      vy: 0,
      r: 4.5 + Math.max(0, Math.min(1, Number(n.importance || 0.5))) * 5.0,
    };
    byId.set(p.id, p);
    return p;
  });

  const links = [];
  for (const e of edges) {
    const a = byId.get(e.src_id);
    const b = byId.get(e.dst_id);
    if (a && b && a !== b) links.push({ a, b, type: e.edge_type, weight: Number(e.weight || 1) });
  }

  // Deterministic offline force settling (no CDN, zero idle CPU loop).
  const iters = count > 90 ? 35 : 65;
  for (let step = 0; step < iters; step++) {
    for (let i = 0; i < count; i++) {
      const a = positioned[i];
      for (let j = i + 1; j < count; j++) {
        const b = positioned[j];
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const d2 = dx * dx + dy * dy + 16;
        const force = 520 / d2;
        const fx = dx * force;
        const fy = dy * force;
        a.vx -= fx;
        a.vy -= fy;
        b.vx += fx;
        b.vy += fy;
      }
    }
    for (const l of links) {
      const dx = l.b.x - l.a.x;
      const dy = l.b.y - l.a.y;
      const d = Math.hypot(dx, dy) || 1;
      const pull = (d - 46) * 0.04;
      const fx = (dx / d) * pull;
      const fy = (dy / d) * pull;
      l.a.vx += fx;
      l.a.vy += fy;
      l.b.vx -= fx;
      l.b.vy -= fy;
    }
    for (const p of positioned) {
      p.vx = (p.vx + (cx - p.x) * 0.015) * 0.82;
      p.vy = (p.vy + (cy - p.y) * 0.015) * 0.82;
      p.x = Math.max(p.r + 10, Math.min(w - p.r - 10, p.x + p.vx));
      p.y = Math.max(p.r + 10, Math.min(h - p.r - 10, p.y + p.vy));
    }
  }
  return { positioned, links };
}

function drawBioGraph() {
  const canvas = $("#bio-graph-canvas");
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(260, Math.round(rect.width || canvas.width || 520));
  const h = Math.max(180, Math.round(rect.height || 220));
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  if (!bioGraphState.nodes.length) {
    ctx.fillStyle = "rgba(180, 215, 240, 0.55)";
    ctx.font = "11px monospace";
    ctx.textAlign = "center";
    ctx.fillText("No biomimetic nodes yet — save a fact or click Plot.", w / 2, h / 2);
    return;
  }

  for (const e of bioGraphState.edges) {
    const active =
      bioGraphState.hoverId != null &&
      (e.a.id === bioGraphState.hoverId || e.b.id === bioGraphState.hoverId);
    ctx.strokeStyle = active ? "rgba(56, 232, 255, 0.72)" : "rgba(148, 195, 230, 0.24)";
    ctx.lineWidth = active ? 1.5 : 1;
    ctx.beginPath();
    ctx.moveTo(e.a.x, e.a.y);
    ctx.lineTo(e.b.x, e.b.y);
    ctx.stroke();
  }

  const focusId = bioGraphState.hoverId ?? bioGraphState.selectedId;
  for (const n of bioGraphState.nodes) {
    const color = BIO_NET_COLORS[n.network] || "#94a3b8";
    const isFocus = n.id === focusId;
    ctx.beginPath();
    ctx.arc(n.x, n.y, isFocus ? n.r + 2.2 : n.r, 0, Math.PI * 2);
    ctx.fillStyle = color;
    ctx.globalAlpha = focusId == null || isFocus ? 0.92 : 0.45;
    ctx.fill();
    if (isFocus) {
      ctx.globalAlpha = 1;
      ctx.strokeStyle = "#f8fafc";
      ctx.lineWidth = 1.6;
      ctx.stroke();
    }
  }
  ctx.globalAlpha = 1;

  // Crisp short labels with edge-aware alignment and node/label collision avoidance.
  const labels = bioGraphState.nodes.slice(0, 8);
  ctx.font = "10px monospace";
  const placed = bioGraphState.nodes.map((node) => ({
    x1: node.x - node.r - 2,
    y1: node.y - node.r - 2,
    x2: node.x + node.r + 2,
    y2: node.y + node.r + 2,
    isNode: true,
    id: node.id,
  }));
  const drawNodeLabel = (n, text, color, isFocused) => {
    const str = String(text || "");
    if (!str) return;
    const tw = ctx.measureText(str).width;
    const pad = isFocused ? 6 : 5;
    let x = n.x + n.r + pad;
    let align = "left";
    if (x + tw > w - 6 && n.x - n.r - pad - tw >= 6) {
      x = n.x - n.r - pad;
      align = "right";
    } else if (x + tw > w - 6) {
      x = Math.max(6, w - 6 - tw);
    }
    const y = Math.min(h - 8, Math.max(12, n.y + 3));
    const bx = align === "right" ? x - tw : x;
    const box = { x1: bx - 2, y1: y - 10, x2: bx + tw + 2, y2: y + 3 };
    if (
      !isFocused &&
      placed.some(
        (p) =>
          p.id !== n.id &&
          box.x1 < p.x2 &&
          box.x2 > p.x1 &&
          box.y1 < p.y2 &&
          box.y2 > p.y1
      )
    ) {
      return;
    }
    placed.push(box);
    ctx.textAlign = align;
    ctx.fillStyle = color;
    ctx.fillText(str, x, y);
  };
  const focused = bioGraphState.nodes.find((n) => n.id === focusId);
  if (focused) {
    drawNodeLabel(focused, String(focused.label || "").slice(0, 28), "#f8fafc", true);
  }
  for (const n of labels) {
    if (n.id === focusId) continue;
    drawNodeLabel(n, String(n.label || "").slice(0, 18), "rgba(220, 240, 255, 0.78)", false);
  }
}

function updateBioGraphDetail(n) {
  const detail = $("#bio-graph-detail");
  if (!detail) return;
  if (!n) {
    detail.textContent = `${bioGraphState.nodes.length} active node(s) · ${bioGraphState.edges.length} edge(s) — hover or click any node to inspect.`;
    return;
  }
  detail.textContent = `[${n.network} | ring ${n.trust_ring} | ${n.wing}] ${n.label} (imp=${n.importance}, conf=${n.confidence}): ${n.content}`;
}

function bindBioGraphEvents() {
  if (bioGraphState.bound) return;
  const canvas = $("#bio-graph-canvas");
  if (!canvas) return;
  bioGraphState.bound = true;

  const hitTest = (ev) => {
    const rect = canvas.getBoundingClientRect();
    const x = ev.clientX - rect.left;
    const y = ev.clientY - rect.top;
    for (let i = bioGraphState.nodes.length - 1; i >= 0; i--) {
      const n = bioGraphState.nodes[i];
      if (Math.hypot(x - n.x, y - n.y) <= n.r + 5) return n;
    }
    return null;
  };

  canvas.addEventListener("mousemove", (ev) => {
    const hit = hitTest(ev);
    const nextId = hit ? hit.id : null;
    if (nextId !== bioGraphState.hoverId) {
      bioGraphState.hoverId = nextId;
      drawBioGraph();
      updateBioGraphDetail(hit || bioGraphState.nodes.find((n) => n.id === bioGraphState.selectedId) || null);
    }
  });
  canvas.addEventListener("mouseleave", () => {
    if (bioGraphState.hoverId != null) {
      bioGraphState.hoverId = null;
      drawBioGraph();
      updateBioGraphDetail(bioGraphState.nodes.find((n) => n.id === bioGraphState.selectedId) || null);
    }
  });
  canvas.addEventListener("click", (ev) => {
    const hit = hitTest(ev);
    bioGraphState.selectedId = hit ? hit.id : null;
    drawBioGraph();
    updateBioGraphDetail(hit);
  });
}

async function loadBiomimeticGraph() {
  const canvas = $("#bio-graph-canvas");
  if (!canvas) return;
  bindBioGraphEvents();
  try {
    const data = await api("/api/biomimetic/graph?max_nodes=80&max_edges=160");
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(260, Math.round(rect.width || canvas.width || 520));
    const h = Math.max(180, Math.round(rect.height || 220));
    const { positioned, links } = layoutBioGraph(data?.nodes || [], data?.edges || [], w, h);
    bioGraphState.nodes = positioned;
    bioGraphState.edges = links;
    drawBioGraph();
    updateBioGraphDetail(null);
  } catch (err) {
    const detail = $("#bio-graph-detail");
    if (detail) detail.textContent = `Graph unavailable: ${err.message}`;
  }
}

async function loadGepaStatus() {
  const box = $("#gepa-status-box");
  if (!box) return;
  try {
    const d = await api("/api/gepa/status");
    const l = d?.latest;
    if (!l) {
      box.textContent = `No GEPA eval runs yet (${d?.canonical_cases ?? 12} canonical tasks ready).`;
      return;
    }
    box.textContent = `Run #${l.id} (${l.label})\nTop1: ${(Number(l.route_top1_acc) * 100).toFixed(1)}% | Top3: ${(Number(l.route_top3_acc) * 100).toFixed(1)}%\nFast-Path: ${(Number(l.fast_path_acc) * 100).toFixed(1)}% | Menu Recall: ${(Number(l.menu_recall) * 100).toFixed(1)}%\nAvg Latency: ${Number(l.avg_latency_ms).toFixed(2)}ms | Menu Tokens: ${Math.round(Number(l.est_menu_tokens || 0))}`;
  } catch (err) {
    box.textContent = `GEPA status error: ${err.message}`;
  }
}

async function loadBriefAndSkills() {
  const bbox = $("#working-brief-box");
  const slist = $("#skills-list");
  try {
    const [b, s] = await Promise.all([
      api("/api/brief").catch(() => null),
      api("/api/skills").catch(() => null),
    ]);
    if (bbox) bbox.textContent = b?.available && b.brief ? b.brief : "Not compiled yet — click Compile.";
    if (slist) {
      const items = Array.isArray(s?.skills) ? s.skills : [];
      slist.replaceChildren();
      if (!items.length) {
        slist.append(node("li", "muted", "No crystallized skills yet."));
      } else {
        for (const sk of items) {
          const li = node("li", "ev-item wa");
          li.style.cursor = "pointer";
          li.title = "Click to view full SKILL.md";
          li.append(node("div", "ev-type", `${sk.name} (uses=${sk.uses}${sk.archived ? ", archived" : ""})`));
          li.append(node("div", "ev-body", sk.summary || ""));
          li.addEventListener("click", async () => {
            try {
              const full = await api(`/api/skills/${encodeURIComponent(sk.slug || sk.name)}`);
              if (bbox) {
                bbox.textContent = full?.ok
                  ? `# SKILL.md: ${full.name} (${full.slug})\n\n${full.content || ""}`
                  : `Skill error: ${full?.reason || "unavailable"}`;
              }
            } catch (err) {
              if (bbox) bbox.textContent = `Skill load error: ${err.message}`;
            }
          });
          slist.append(li);
        }
      }
    }
  } catch { /* ignore */ }
}

async function loadPlugins() {
  const box = $("#plugins-list");
  if (!box) return;
  try {
    const [plugins, mcp] = await Promise.all([
      api("/api/plugins"),
      api("/api/mcp/servers").catch(() => ({ servers: [] })),
    ]);
    const list = Array.isArray(plugins) ? plugins : [];
    const onCount = list.filter((p) => p.ok || p.enabled || p.loaded).length;
    if ($("#plugins-summary")) $("#plugins-summary").textContent = `${onCount}/${list.length} active · ${(mcp?.servers || []).length} MCP`;
    box.replaceChildren();
    for (const p of list) {
      const isArchived = p.error === "archived";
      const isOk = Boolean(p.ok || p.loaded || p.enabled);
      const tCount = typeof p.tools === "number" ? p.tools : (Array.isArray(p.tools) ? p.tools.length : (p.tool_count ?? 0));
      const card = node("div", `plugin-card${isOk ? " on" : ""}`);
      const top = node("div", "top");
      top.append(node("span", "", p.name));
      const badgeLabel = p.loaded ? "LOADED" : p.ok ? "ONLINE" : p.enabled ? "ON" : isArchived ? "ARCHIVED" : p.error ? "ERR" : "OFF";
      const badgeCls = isOk ? "ok" : isArchived ? "" : p.error ? "bad" : "";
      top.append(node("span", `badge ${badgeCls}`, badgeLabel));
      card.append(top);
      card.append(node("div", "muted", `${p.kind || p.category || "plugin"} · ${tCount} tools`));
      box.append(card);
    }
    for (const s of (mcp?.servers || [])) {
      const card = node("div", `plugin-card${s.enabled ? " on" : ""}`);
      const top = node("div", "top");
      top.append(node("span", "", `MCP: ${s.name}`));
      top.append(node("span", `badge ${s.connected ? "ok" : s.enabled ? "warn" : ""}`, s.connected ? "CONNECTED" : s.enabled ? "ENABLED" : "OFF"));
      card.append(top);
      card.append(node("div", "muted", `${s.transport || "stdio"}`));
      box.append(card);
    }
  } catch (err) {
    box.replaceChildren(node("div", "muted", `Plugin load error: ${err.message}`));
  }
}

async function loadSchedules() {
  const list = $("#schedules-list");
  if (!list) return;
  try {
    const data = await api("/api/schedules");
    const jobs = Array.isArray(data?.jobs) ? data.jobs : [];
    list.replaceChildren();
    if (!jobs.length) {
      list.append(node("li", "muted", "No scheduled jobs configured."));
      return;
    }
    for (const j of jobs) {
      const li = node("li", `ev-item ${j.enabled ? "wa" : ""}`);
      const top = node("div", "ev-top");
      top.append(node("span", "ev-type", j.name || j.id));
      const actions = node("div", "head-actions");
      actions.append(node("span", `badge ${j.enabled ? "ok" : ""}`, j.enabled ? "ACTIVE" : "PAUSED"));
      const runBtn = node("button", "hud-btn ghost xs", "Run");
      runBtn.type = "button";
      runBtn.addEventListener("click", async () => {
        try {
          await api(`/api/schedules/${encodeURIComponent(j.id)}/run`, {
            method: "POST",
            body: JSON.stringify({ approved: true }),
          });
          loadSchedules();
        } catch (err) {
          showAlert(`Run job failed: ${err.message}`);
        }
      });
      const toggleBtn = node("button", "hud-btn ghost xs", j.enabled ? "Pause" : "Resume");
      toggleBtn.type = "button";
      toggleBtn.addEventListener("click", async () => {
        try {
          await api(`/api/schedules/${encodeURIComponent(j.id)}/enabled`, {
            method: "POST",
            body: JSON.stringify({ enabled: !j.enabled, approved: true }),
          });
          loadSchedules();
        } catch (err) {
          showAlert(`Toggle job failed: ${err.message}`);
        }
      });
      const delBtn = node("button", "hud-btn danger xs", "Delete");
      delBtn.type = "button";
      delBtn.addEventListener("click", async () => {
        if (!confirm(`Delete scheduled job "${j.name || j.id}"?`)) return;
        try {
          await api(`/api/schedules/${encodeURIComponent(j.id)}?approved=true`, { method: "DELETE" });
          loadSchedules();
        } catch (err) {
          showAlert(`Delete job failed: ${err.message}`);
        }
      });
      actions.append(runBtn, toggleBtn, delBtn);
      top.append(actions);
      li.append(top);
      li.append(node("div", "ev-body", `${j.tool || ""} · ${JSON.stringify(j.schedule || {})}`));
      list.append(li);
    }
  } catch { /* ignore */ }
}

async function loadWatcher() {
  const list = $("#watcher-list");
  if (!list) return;
  try {
    const data = await api("/api/system/watcher/events?limit=30");
    const events = Array.isArray(data?.events) ? data.events : [];
    list.replaceChildren();
    if (!events.length) {
      list.append(node("li", "muted", "No file watcher events yet."));
      return;
    }
    for (const e of events) {
      const li = node("li", "ev-item step");
      const top = node("div", "ev-top");
      top.append(node("span", "ev-type", e.event_type || e.kind || "file"));
      top.append(node("span", "ev-time", fmtTime(e.timestamp)));
      li.append(top);
      li.append(node("div", "ev-body", e.path || e.src_path || JSON.stringify(e)));
      list.append(li);
    }
  } catch { /* ignore */ }
}

async function loadForgeAudit() {
  const list = $("#forge-list");
  if (!list) return;
  try {
    const data = await api("/api/forge/audit");
    const plugins = Array.isArray(data?.plugins) ? data.plugins : [];
    list.replaceChildren();
    const summary = node("li", "ev-item wa");
    summary.append(node("div", "ev-type", `AUDIT: ${data?.plugin_count ?? plugins.length} plugins`));
    summary.append(node("div", "ev-body", `Missing cfg: ${(data?.missing_config || []).length} · Orphan: ${(data?.orphan_config || []).length} · Missing tests: ${(data?.missing_tests || []).length}`));
    list.append(summary);
    for (const p of plugins) {
      const hasGap = !p.in_config || !p.has_tests;
      const li = node("li", `ev-item ${hasGap ? "think" : "step"}`);
      const top = node("div", "ev-top");
      top.append(node("span", "ev-type", p.name));
      top.append(node("span", `badge ${p.built_in ? "hot" : "ok"}`, p.built_in ? "BUILT-IN" : "FORGED"));
      li.append(top);
      li.append(node("div", "ev-body", `cfg=${p.in_config ? (p.profile_enabled ?? p.config_enabled ? "ON" : "OFF") : "MISSING"} · tests=${p.has_tests ? "YES" : "NO"}`));
      list.append(li);
    }
  } catch (err) {
    list.replaceChildren(node("li", "muted", `Forge audit error: ${err.message}`));
  }
}

// ── Full-PC Explorer, AST Code Graph & Warm Console ──────────────────────────

function parentFolderPath(p) {
  const s = String(p || "").trim();
  if (!s || /^[a-zA-Z]:\\?$/.test(s)) return s || "D:\\";
  const cleaned = s.replace(/[\\/]+$/, "");
  const idx = Math.max(cleaned.lastIndexOf("\\"), cleaned.lastIndexOf("/"));
  if (idx < 0) return ".";
  if (idx === 2 && /^[a-zA-Z]:/.test(cleaned)) return cleaned.slice(0, 3);
  return cleaned.slice(0, idx) || ".";
}

async function readFilePreview(filePath) {
  const title = $("#preview-title");
  const body = $("#preview-body");
  if (!body) return;
  if (title) title.textContent = `FILE: ${filePath}`;
  body.textContent = "Reading file…";
  try {
    const res = await api(`/api/system/files/read?path=${encodeURIComponent(filePath)}&max_bytes=65536`);
    if (res?.ok) {
      const meta = `// ${res.path} (${fmtBytes(res.size)}${res.truncated ? ", truncated" : ""})\n`;
      body.textContent = meta + (res.content ?? "");
    } else {
      body.textContent = `Cannot read file: ${res?.reason || "unavailable"}`;
    }
  } catch (err) {
    body.textContent = `Read error: ${err.message}`;
  }
}

async function readSymbolSnippet(path, symbol, startLine, endLine) {
  const title = $("#preview-title");
  const body = $("#preview-body");
  if (!body) return;
  if (title) title.textContent = `AST: ${symbol || path}`;
  body.textContent = "Loading symbol snippet…";
  try {
    const qs = new URLSearchParams({ path: path || "", symbol: symbol || "" });
    if (startLine) qs.set("start_line", String(startLine));
    if (endLine) qs.set("end_line", String(endLine));
    const res = await api(`/api/code_graph/snippet?${qs.toString()}`);
    if (res?.ok) {
      body.textContent = `// ${res.path}:${res.start_line}-${res.end_line} (${res.total_lines} lines total)\n${res.content || ""}`;
    } else {
      body.textContent = `Snippet error: ${res?.reason || "not found"}`;
    }
  } catch (err) {
    body.textContent = `Snippet error: ${err.message}`;
  }
}

async function trashPath(targetPath) {
  if (!confirm(`Move to Recycle Bin? [y/N]\n\n${targetPath}`)) return;
  try {
    const res = await api("/api/system/files/trash", {
      method: "POST",
      body: JSON.stringify({ path: targetPath, approved: true }),
    });
    if (res?.ok === false && res.reason) showAlert(`Trash failed: ${res.reason}`);
    else loadFiles(state.fsPath);
  } catch (err) {
    showAlert(`Trash failed: ${err.message}`);
  }
}

async function loadFiles(folder) {
  const list = $("#fs-list");
  const nav = $("#fs-path-input");
  if (!list) return;
  const target = String(folder || "D:\\").trim();
  list.replaceChildren(node("li", "muted", `Loading ${target}…`));
  try {
    const data = await api(`/api/system/files?folder=${encodeURIComponent(target)}&limit=120`);
    if (data?.path) {
      state.fsPath = data.path;
      if (nav) nav.value = data.path;
    } else {
      state.fsPath = target;
      if (nav) nav.value = target;
    }
    const items = Array.isArray(data?.files) ? data.files : [];
    list.replaceChildren();
    if (!data?.available) {
      list.append(node("li", "muted", data?.reason || `Cannot open ${target}`));
      return;
    }
    if (!items.length) {
      list.append(node("li", "muted", "Folder is empty."));
      return;
    }
    for (const entry of items) {
      const li = node("li", "fs-row");
      const info = node("div", "fs-info");
      info.style.cursor = "pointer";
      info.append(node("strong", "", `${entry.is_dir ? "[DIR] " : ""}${entry.name}`));
      info.append(node("div", "muted mono", `${entry.is_dir ? "folder" : fmtBytes(entry.size)} · ${fmtDateTime(entry.modified)}`));
      info.addEventListener("click", () => {
        if (entry.is_dir) loadFiles(entry.path);
        else readFilePreview(entry.path);
      });
      const act = node("div", "head-actions");
      const delBtn = node("button", "hud-btn ghost xs", "Trash");
      delBtn.type = "button";
      delBtn.addEventListener("click", (e) => { e.stopPropagation(); trashPath(entry.path); });
      act.append(delBtn);
      li.append(info, act);
      list.append(li);
    }
  } catch (err) {
    list.replaceChildren(node("li", "muted", `Explorer error: ${err.message}`));
  }
}

async function runPcSearch(query) {
  const list = $("#fs-list");
  if (!list) return;
  const q = String(query || "").trim();
  if (!q) return loadFiles(state.fsPath || "D:\\");
  list.replaceChildren(node("li", "muted", `Searching files & AST symbols for "${q}"…`));
  try {
    const folder = state.fsPath || ".";
    const res = await api(`/api/pc/search?q=${encodeURIComponent(q)}&folder=${encodeURIComponent(folder)}&limit=30`);
    const files = Array.isArray(res?.files) ? res.files : [];
    const symbols = Array.isArray(res?.symbols) ? res.symbols : [];
    list.replaceChildren();
    const head = node("li", "muted mono", `Engines: ${res?.file_engine || "?"} + ${res?.code_graph_engine || "?"} · ${files.length} files · ${symbols.length} AST symbols`);
    list.append(head);

    if (symbols.length) {
      list.append(node("li", "subhead", `AST SYMBOLS (${symbols.length})`));
      for (const s of symbols) {
        const li = node("li", "fs-row");
        const info = node("div", "fs-info");
        info.style.cursor = "pointer";
        info.append(node("strong", "", `${s.kind || "sym"} ${s.qualname || s.name}`));
        info.append(node("div", "muted mono", `${s.path}:${s.start_line}-${s.end_line}`));
        info.addEventListener("click", () => readSymbolSnippet(s.path, s.qualname || s.name, s.start_line, s.end_line));
        li.append(info);
        list.append(li);
      }
    }
    if (files.length) {
      list.append(node("li", "subhead", `MATCHING FILES (${files.length})`));
      for (const f of files) {
        const li = node("li", "fs-row");
        const info = node("div", "fs-info");
        info.style.cursor = "pointer";
        info.append(node("strong", "", f.name || f.path));
        info.append(node("div", "muted mono", f.path || ""));
        info.addEventListener("click", () => {
          if (f.is_dir) loadFiles(f.path);
          else readFilePreview(f.path);
        });
        const act = node("div", "head-actions");
        const delBtn = node("button", "hud-btn ghost xs", "Trash");
        delBtn.type = "button";
        delBtn.addEventListener("click", (e) => { e.stopPropagation(); trashPath(f.path); });
        act.append(delBtn);
        li.append(info, act);
        list.append(li);
      }
    }
    if (!files.length && !symbols.length) {
      list.append(node("li", "muted", `No files or symbols matched "${q}".`));
    }
  } catch (err) {
    list.replaceChildren(node("li", "muted", `Search error: ${err.message}`));
  }
}

function appendTermEntry(label, body, tone = "") {
  const out = $("#term-output");
  if (!out) return;
  const entry = node("div", `term-entry ${tone}`.trim());
  entry.append(node("div", "ev-type", label));
  const pre = node("pre", "mono");
  pre.style.margin = "2px 0 0";
  pre.style.whiteSpace = "pre-wrap";
  pre.textContent = body;
  entry.append(pre);
  out.append(entry);
  out.scrollTop = out.scrollHeight;
}

async function runTermExec(engine, code, approvedDelete = false) {
  const cmd = String(code || "").trim();
  if (!cmd) return;
  const endpoint = engine === "python" ? "/api/exec/python" : "/api/exec/shell";
  const payload = engine === "python"
    ? { code: cmd, approved_delete: approvedDelete }
    : { command: cmd, approved_delete: approvedDelete };
  const bar = $("#term-approve-bar");
  const barText = $("#term-approve-text");
  try {
    const res = await api(endpoint, { method: "POST", body: JSON.stringify(payload) });
    if (res?.decision === "approval_required") {
      state.pendingTermExec = { engine, code: cmd };
      if (barText) barText.textContent = `Delete detected (${(res.symbols || []).join(", ") || res.reason || "delete"}). Execute? [y/N]`;
      bar?.classList.remove("hidden");
      appendTermEntry(`[${engine.toUpperCase()}] y/N GATE`, `${res.reason || "Delete confirmation required"}\n> ${cmd}`, "warn");
      return;
    }
    state.pendingTermExec = null;
    bar?.classList.add("hidden");
    const chunks = [`> ${cmd}`];
    if (res?.stdout) chunks.push(res.stdout.trimEnd());
    if (res?.stderr) chunks.push(`STDERR:\n${res.stderr.trimEnd()}`);
    if (!res?.stdout && !res?.stderr) chunks.push(res?.ok ? "(ok, no output)" : (res?.reason || "failed"));
    const rc = res?.returncode !== undefined ? `rc=${res.returncode}` : (res?.ok ? "ok" : "err");
    appendTermEntry(`[${engine.toUpperCase()}] ${rc} · ${fmtMs(res?.duration_ms)}`, chunks.join("\n"), res?.ok ? "ok" : "err");
  } catch (err) {
    appendTermEntry(`[${engine.toUpperCase()}] ERROR`, `> ${cmd}\n${err.message}`, "err");
  }
}

async function runQuickOsControl(op) {
  try {
    if (op === "lock") {
      const res = await api("/api/system/power", { method: "POST", body: JSON.stringify({ action: "lock", dry_run: false, confirm: "lock", approved: true }) });
      if (res?.ok === false && res.reason) showAlert(`Lock PC: ${res.reason}`);
    } else if (op === "mute" || op === "unmute") {
      const res = await api("/api/system/volume/set", { method: "POST", body: JSON.stringify({ action: op, approved: true }) });
      if (res?.ok === false && res.reason) showAlert(`${op}: ${res.reason}`);
    } else if (op === "screenshot") {
      const res = await api("/api/automation/screenshot", { method: "POST", body: JSON.stringify({}) });
      const msg = res?.path ? `Screenshot saved: ${res.path}` : (res?.reason || JSON.stringify(res).slice(0, 140));
      showAlert(msg);
    } else if (op === "sleep") {
      if (!confirm("Put this PC to Sleep now?")) return;
      const res = await api("/api/system/power", { method: "POST", body: JSON.stringify({ action: "sleep", dry_run: false, confirm: "sleep", approved: true }) });
      if (res?.ok === false && res.reason) showAlert(`Sleep PC: ${res.reason}`);
    }
  } catch (err) {
    showAlert(`PC control (${op}) failed: ${err.message}`);
  }
}

async function runLayer0RouteTest(query) {
  const out = $("#router-test-out");
  const q = String(query || "").trim();
  if (!out || !q) return;
  out.textContent = "Routing…";
  try {
    const res = await api("/api/layer0/route", { method: "POST", body: JSON.stringify({ query: q, top_k: 5 }) });
    const top = res?.top || res?.matches?.[0];
    if (!top) {
      out.textContent = `No match (${fmtMs(res?.latency_ms)})`;
      return;
    }
    out.textContent = `Top: ${top.name} [${top.kind}] score=${Number(top.score || 0).toFixed(3)} · confident=${Boolean(res.confident)} · ${res.source} · ${fmtMs(res.latency_ms)}`;
  } catch (err) {
    out.textContent = `Route error: ${err.message}`;
  }
}

// ── Persistent Real-Time WebSocket Stream ─────────────────────────────────────

function setWsBadge(live, label) {
  const el = $("#ws-status");
  if (!el) return;
  el.className = `ws-badge${live ? " live" : ""}`;
  el.replaceChildren(node("span", "ws-dot"), document.createTextNode(label));
}

function connectEventsWs() {
  clearTimeout(state.wsRetryTimer);
  try {
    if (state.eventsWs) { state.eventsWs.close(); state.eventsWs = null; }
  } catch { /* ignore */ }
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const tok = localStorage.getItem(TOKEN_KEY) || "";
  const protocols = ["jarvis.events"];
  if (tok) {
    const encoded = Array.from(new TextEncoder().encode(tok), byte => byte.toString(16).padStart(2, "0")).join("");
    protocols.push("jarvis.token." + encoded);
  }
  const ws = new WebSocket(`${proto}://${location.host}/api/ws/__events__`, protocols);
  state.eventsWs = ws;

  ws.onopen = () => {
    if (state.eventsWs !== ws) return;
    state.wsRetryMs = 1200;
    setWsBadge(true, "WS LIVE");
  };

  ws.onmessage = (msg) => {
    let ev;
    try { ev = JSON.parse(msg.data); } catch { return; }
    const type = String(ev.type || "");
    const p = ev.data || ev.payload || {};
    pushLiveEvent({ type, timestamp: ev.timestamp || new Date().toISOString(), source: ev.source || "ws", payload: p });

    if (type.startsWith("agent.")) updateWaRun(type, p, ev.timestamp);
    if (type === "whatsapp.received") {
      state.waRevision++;
      state.selectedWaKey = null;
      state.waLivePending.set(waKey(p), {
        sender_last4: p.sender_last4,
        session_id: p.session_id,
        message: p.message,
        sent_at: p.sent_at || ev.timestamp,
      });
      if (state.activeView !== "whatsapp") {
        const b = $("#badge-wa");
        if (b) { b.textContent = String((Number(b.textContent) || 0) + 1); b.classList.remove("hidden"); }
      }
      setCoreState("wa", "WA INBOUND", "RECEIVED", `CHANNEL: WA •••${p.sender_last4 || ""}`, "MODEL: ROUTING…", p.message || "", { in: "active" });
      renderWhatsAppList();
    } else if (type === "whatsapp.inbound") {
      const key = waKey(p);
      const pending = state.waLivePending.get(key);
      state.waLivePending.delete(key);
      if (pending) {
        state.waTrace = [{ ...pending, ...p }, ...state.waTrace.filter(row => waKey(row) !== key)].slice(0, 40);
        renderWhatsAppList();
      }
      setCoreState("idle", "WA REPLIED", "STANDBY", `CHANNEL: WA •••${p.sender_last4 || ""}`, p.decision || "done", p.reply || "", { in: "done", route: "done", think: "done", exec: "done", out: "done" });
      loadWhatsAppTrace();
    } else if (type === "agent.received") {
      setCoreState("thinking", "PLANNING", "ROUTING", `CHANNEL: ${p.session_id || "AGENT"}`, `REQ: ${p.requested_backend || "AUTO"}`, p.goal || "", { in: "done", route: "active" });
    } else if (type === "agent.thinking") {
      setCoreState("thinking", "THINKING", p.intent?.toUpperCase() || "PLAN", `RUN: ${p.run_id}`, `MODEL: ${String(p.backend || "auto").toUpperCase()} (${fmtMs(p.plan_ms)})`, p.thinking || p.goal_summary || "", { in: "done", route: "done", think: "active" });
    } else if (type === "agent.step_start") {
      setCoreState("executing", "EXECUTING", `STEP #${p.step?.id || ""}`, `TOOL: ${p.step?.tool || ""}`, undefined, JSON.stringify(p.step?.arguments || {}), { in: "done", route: "done", think: "done", exec: "active" });
    } else if (type === "agent.step_repair") {
      setCoreState("thinking", "SELF-REPAIR", "PIVOTING", `FROM: ${p.from_tool}`, `TO: ${p.to_tool}`, p.reason || "", { in: "done", route: "done", think: "warn", exec: "active" });
    } else if (type === "agent.awaiting_approval") {
      showApprovalBanner(p.run_id, p.step, "");
    } else if (type === "agent.done") {
      if (state.pendingApproval && state.pendingApproval.run_id === p.run_id) hideApprovalBanner();
      setCoreState(p.status === "failed" ? "error" : "idle", p.status === "failed" ? "FAILED" : "COMPLETE", "STANDBY", `RUN: ${p.run_id}`, `MODEL: ${String(p.backend || "auto").toUpperCase()}`, (p.final_answer || "").slice(0, 180), { in: "done", route: "done", think: "done", exec: "done", out: "done" });
      loadRuns();
      loadWhatsAppTrace();
    } else if (type === "system.alert" || type === "schedule.failed") {
      showAlert(`${type}: ${prettyJson(p, 160)}`);
    } else if (type === "browser_handoff_required") {
      switchView("browser");
      loadBrowserLive();
    } else if (state.activeView === "browser" && (type === "agent.tool_done" || type === "agent.step")) {
      loadBrowserLive();
    }
  };

  ws.onclose = () => {
    if (state.eventsWs !== ws) return;
    setWsBadge(false, "RECONNECT");
    if (!state.authRequired) state.wsRetryTimer = setTimeout(connectEventsWs, state.wsRetryMs);
    state.wsRetryMs = Math.min(12000, Math.round(state.wsRetryMs * 1.5));
  };
  ws.onerror = () => ws.close();
}

// ── Wire Controls & Boot ──────────────────────────────────────────────────────

function bindUI() {
  if ($("#session-label")) $("#session-label").textContent = state.sessionId;

  $$(".nav-btn").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.view)));

  $("#refresh-browser-btn")?.addEventListener("click", () => loadBrowserLive());
  $("#close-browser-btn")?.addEventListener("click", async () => {
    try { await api("/api/browser/close", { method: "POST", body: "{}" }); } catch {}
    loadBrowserLive();
  });
  $("#browser-handoff-resume-btn")?.addEventListener("click", async () => {
    const sid = $("#browser-handoff-resume-btn")?.dataset.sessionId;
    if (!sid) return;
    try { await api(`/api/browser/handoff/resume/${encodeURIComponent(sid)}`, { method: "POST", body: "{}" }); } catch {}
    loadBrowserLive();
  });
  setInterval(() => {
    if (state.activeView === "browser") loadBrowserLive();
  }, 2500);

  $("#sleep-wake-btn")?.addEventListener("click", async () => {
    const btn = $("#sleep-wake-btn");
    if (!btn || btn.disabled) return;
    const isSleeping = btn.dataset.sleeping === "1";
    btn.disabled = true;
    try {
      if (!isSleeping) {
        btn.textContent = "Sleeping…";
        await api("/api/models/sleep", { method: "POST", body: JSON.stringify({}) });
        btn.dataset.sleeping = "1";
        btn.textContent = "Wake Model";
        showAlert("LLM hibernated to NVMe — model RAM freed (0 MB).");
      } else {
        btn.textContent = "Waking…";
        const res = await api("/api/models/wake", { method: "POST", body: JSON.stringify({}) });
        btn.dataset.sleeping = "0";
        btn.textContent = "Sleep / Free RAM";
        const info = res?.restored
          ? `NVMe reload ${res.nvme_reload_ms ?? "--"} ms, KV restore ${res.kv_restore_ms ?? "--"} ms`
          : `reload ${res?.nvme_reload_ms ?? "--"} ms`;
        showAlert(`LLM awake (${info}).`);
      }
      loadModels();
    } catch (err) {
      btn.textContent = isSleeping ? "Wake Model" : "Sleep / Free RAM";
      showAlert(`Sleep/Wake failed: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });

  $("#token-btn")?.addEventListener("click", () => {
    $("#auth-banner")?.classList.toggle("hidden");
    $("#token-input")?.focus();
  });

  $("#forget-token")?.addEventListener("click", () => {
    localStorage.removeItem(TOKEN_KEY);
    location.reload();
  });

  $("#auth-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const val = ($("#token-input")?.value || "").trim();
    if (!val) return;
    const submit = e.currentTarget.querySelector('[type="submit"]');
    const error = $("#auth-error");
    if (submit.disabled) return;
    submit.disabled = true;
    error.textContent = "";
    try {
      await api("/api/plugins", { headers: { Authorization: `Bearer ${val}` } });
      localStorage.setItem(TOKEN_KEY, val);
      $("#token-input").value = "";
      state.authRequired = false;
      hideAuthBanner();
      connectEventsWs();
      await bootData();
    } catch (err) {
      error.textContent = err.message || "Gateway unavailable";
    } finally {
      submit.disabled = false;
    }
  });

  $("#dismiss-alert")?.addEventListener("click", () => $("#runtime-alert")?.classList.add("hidden"));
  $("#approval-yes-btn")?.addEventListener("click", () => resolveApproval(true));
  $("#approval-no-btn")?.addEventListener("click", () => resolveApproval(false));

  $("#kill-all-btn")?.addEventListener("click", async () => {
    try {
      const res = await api("/api/agent/kill_all", { method: "POST", body: JSON.stringify({}) });
      showAlert(`Global Kill Switch triggered — cancelled ${res.cancelled_count ?? (res.cancelled || []).length} run(s).`);
      hideApprovalBanner();
      setCoreState("error", "KILLED", "HALTED", "CHANNEL: KILL", "ALL STOPPED", "All running & pending tasks halted.");
      loadRuns();
    } catch (err) {
      showAlert(`Kill All failed: ${err.message}`);
    }
  });

  $("#cancel-live")?.addEventListener("click", async () => {
    if (state.activeRunId) {
      await api("/api/agent/cancel", { method: "POST", body: JSON.stringify({ run_id: state.activeRunId }) }).catch(() => {});
    }
  });

  $("#chat-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    const box = $("#message");
    const text = box.value;
    box.value = "";
    sendChat(text);
  });

  $("#message")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("#chat-form")?.requestSubmit();
    }
  });

  $$(".quick-chip").forEach((c) => c.addEventListener("click", () => sendChat(c.dataset.prompt)));

  $("#new-chat")?.addEventListener("click", () => {
    state.sessionId = "web-" + Math.random().toString(36).slice(2, 10);
    localStorage.setItem(SESSION_KEY, state.sessionId);
    if ($("#session-label")) $("#session-label").textContent = state.sessionId;
    $("#transcript")?.replaceChildren(node("div", "empty", "New session started. Ready for commands."));
  });

  $("#clear-chat")?.addEventListener("click", async () => {
    await api("/api/chat/clear", { method: "POST", body: JSON.stringify({ session_id: state.sessionId }) }).catch(() => {});
    $("#transcript")?.replaceChildren(node("div", "empty", "Chat history cleared."));
  });

  $("#clear-wa")?.addEventListener("click", async () => {
    await api("/api/chat/clear", { method: "POST", body: JSON.stringify({ scope: "whatsapp" }) }).catch(() => {});
    state.waTrace = [];
    state.waLivePending.clear();
    state.selectedWaKey = null;
    state.waRevision++;
    renderWhatsAppList();
    $("#wa-xray-body")?.replaceChildren(node("div", "empty", "WhatsApp history cleared."));
  });

  $("#clear-activity")?.addEventListener("click", async () => {
    await api("/api/chat/clear", { method: "POST", body: JSON.stringify({ scope: "worklists" }) }).catch(() => {});
    loadRuns();
  });

  $("#refresh-models")?.addEventListener("click", loadModels);
  $("#refresh-models-2")?.addEventListener("click", loadModels);
  $("#refresh-runtime")?.addEventListener("click", loadSystemTelemetry);
  $("#refresh-system")?.addEventListener("click", () => { loadSystemTelemetry(); loadProcesses(); loadAudit(); loadLayer0Status(); });
  $("#index-graph-btn")?.addEventListener("click", async () => {
    const box = $("#layer0-status-box");
    if (box) box.textContent = "Indexing src/ AST graph…";
    try {
      const res = await api("/api/code_graph/index", { method: "POST", body: JSON.stringify({}) });
      if (box) box.textContent = `Indexed ${res.indexed_files} files (${res.symbols_added} symbols, ${res.calls_added} calls).`;
      loadLayer0Status();
    } catch (err) {
      if (box) box.textContent = `Index error: ${err.message}`;
    }
  });
  $("#compile-brief-btn")?.addEventListener("click", async () => {
    const box = $("#working-brief-box");
    if (box) box.textContent = "Compiling Sleep-Time <working_brief>…";
    try {
      const res = await api("/api/sleep/run", { method: "POST", body: JSON.stringify({}) });
      if (box) box.textContent = res.brief || "(empty)";
    } catch (err) {
      if (box) box.textContent = `Compile error: ${err.message}`;
    }
  });
  $("#refresh-events")?.addEventListener("click", loadEventsRecent);
  $("#event-filter")?.addEventListener("change", renderEventStream);
  $("#refresh-wa")?.addEventListener("click", () => { loadWhatsAppStatus(); loadWhatsAppTrace(); });
  $("#refresh-runs")?.addEventListener("click", loadRuns);
  $("#refresh-audit")?.addEventListener("click", loadAudit);
  $("#proc-filter")?.addEventListener("input", renderProcesses);
  $("#refresh-memory-pane")?.addEventListener("click", () => { loadMemoryPane(); loadBriefAndSkills(); });
  $("#refresh-plugins")?.addEventListener("click", loadPlugins);
  $("#refresh-schedules")?.addEventListener("click", loadSchedules);
  $("#refresh-watcher")?.addEventListener("click", loadWatcher);
  $("#refresh-forge")?.addEventListener("click", loadForgeAudit);

  $("#watcher-start-btn")?.addEventListener("click", async () => {
    try {
      await api("/api/system/watcher/start", { method: "POST", body: JSON.stringify({ approved: true }) });
      loadWatcher();
    } catch (err) { showAlert(`Watcher start failed: ${err.message}`); }
  });
  $("#watcher-stop-btn")?.addEventListener("click", async () => {
    try {
      await api("/api/system/watcher/stop", { method: "POST", body: JSON.stringify({ approved: true }) });
      loadWatcher();
    } catch (err) { showAlert(`Watcher stop failed: ${err.message}`); }
  });

  $("#wa-send-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const to = ($("#wa-send-to")?.value || "").trim();
    const text = ($("#wa-send-text")?.value || "").trim();
    const path = ($("#wa-send-path")?.value || "").trim();
    if (!to || (!text && !path)) {
      showAlert("Provide a recipient and either message text or a file path.");
      return;
    }
    try {
      const res = await api("/api/whatsapp/send", {
        method: "POST",
        body: JSON.stringify({ to, text, path }),
      });
      if (res?.ok === false || res?.error || res?.reason) {
        showAlert(`WhatsApp send: ${res.reason || res.error || "failed"}`);
      } else {
        $("#wa-send-text").value = "";
        $("#wa-send-path").value = "";
        showAlert(`WhatsApp sent to ${to}`, "ok");
        loadWhatsAppTrace();
      }
    } catch (err) {
      showAlert(`WhatsApp send failed: ${err.message}`);
    }
  });

  $("#fs-up-btn")?.addEventListener("click", () => loadFiles(parentFolderPath(state.fsPath)));
  $$(".fs-jump").forEach((b) => b.addEventListener("click", () => loadFiles(b.dataset.path)));
  $("#fs-nav-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    loadFiles($("#fs-path-input")?.value || "D:\\");
  });
  $("#pc-search-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    runPcSearch($("#pc-search-input")?.value || "");
  });
  $("#term-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    const input = $("#term-input");
    const cmd = input?.value || "";
    if (!cmd.trim()) return;
    if (input) input.value = "";
    runTermExec($("#term-engine")?.value || "shell", cmd, false);
  });
  $("#term-clear-btn")?.addEventListener("click", () => {
    $("#term-output")?.replaceChildren(node("div", "muted mono", "Console cleared."));
  });
  $("#term-approve-yes")?.addEventListener("click", () => {
    const p = state.pendingTermExec;
    if (p) runTermExec(p.engine, p.code, true);
  });
  $("#term-approve-no")?.addEventListener("click", () => {
    state.pendingTermExec = null;
    $("#term-approve-bar")?.classList.add("hidden");
    appendTermEntry("[GATE] CANCELLED", "Delete aborted by user [N].", "warn");
  });
  $("#preview-clear-btn")?.addEventListener("click", () => {
    if ($("#preview-title")) $("#preview-title").textContent = "FILE / SYMBOL INSPECTOR";
    if ($("#preview-body")) $("#preview-body").textContent = "Cleared.";
  });

  $$(".os-ctrl").forEach((b) => b.addEventListener("click", () => runQuickOsControl(b.dataset.op)));
  $("#router-test-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    runLayer0RouteTest($("#router-test-input")?.value || "");
  });

  $("#compile-brief-llm-btn")?.addEventListener("click", async () => {
    const box = $("#working-brief-box");
    if (box) box.textContent = "Compiling Sleep-Time <working_brief> with local LLM…";
    try {
      const res = await api("/api/sleep/run?use_llm=true", { method: "POST", body: JSON.stringify({}) });
      if (box) box.textContent = res.brief || "(empty)";
    } catch (err) {
      if (box) box.textContent = `LLM compile error: ${err.message}`;
    }
  });
  $("#curate-skills-btn")?.addEventListener("click", async () => {
    try {
      const res = await api("/api/skills/curate", { method: "POST", body: JSON.stringify({}) });
      showAlert(`Skills curated — archived: ${(res?.archived || []).length}`, "ok");
      loadBriefAndSkills();
    } catch (err) {
      showAlert(`Curate failed: ${err.message}`);
    }
  });
  $("#run-gepa-btn")?.addEventListener("click", async () => {
    const box = $("#gepa-status-box");
    if (box) box.textContent = "Running offline GEPA Pareto evaluation…";
    try {
      await api("/api/gepa/eval?label=hud-manual", { method: "POST", body: JSON.stringify({}) });
      await loadGepaStatus();
    } catch (err) {
      if (box) box.textContent = `GEPA eval error: ${err.message}`;
    }
  });
  $("#bio-graph-refresh-btn")?.addEventListener("click", () => { loadBiomimeticGraph(); });
  $("#bio-decay-btn")?.addEventListener("click", async () => {
    const box = $("#bio-status-box");
    if (box) box.textContent = "Running biomimetic decay & consolidation…";
    try {
      const res = await api("/api/biomimetic/consolidate", { method: "POST", body: JSON.stringify({}) });
      showAlert(`Consolidated: decayed=${res?.decayed ?? 0}, pruned=${res?.pruned ?? 0}`, "ok");
      await Promise.all([loadBiomimeticStatus(), loadBiomimeticGraph()]);
    } catch (err) {
      if (box) box.textContent = `Consolidate error: ${err.message}`;
    }
  });
  $("#harness-evolve-btn")?.addEventListener("click", async () => {
    const box = $("#bio-status-box");
    if (box) box.textContent = "Evolving retrieval fusion weights against GEPA…";
    try {
      const res = await api("/api/harness/evolve?label=hud-evolve", { method: "POST", body: JSON.stringify({}) });
      showAlert(`Harness evolve: score=${Number(res?.score || 0).toFixed(4)} promoted=${Boolean(res?.promoted)}`, "ok");
      await Promise.all([loadBiomimeticStatus(), loadGepaStatus()]);
    } catch (err) {
      if (box) box.textContent = `Evolve error: ${err.message}`;
    }
  });
  $("#delegate-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const role = ($("#delegate-role")?.value || "researcher").trim();
    const goal = ($("#delegate-goal")?.value || "").trim();
    if (!goal) return;
    try {
      showAlert(`Delegating [${role}] sub-worker…`, "info");
      const res = await api("/api/agent/delegate", {
        method: "POST",
        body: JSON.stringify({ role, goal, session_id: state.sessionId }),
      });
      $("#delegate-goal").value = "";
      state.selectedRunId = res.run_id;
      showAlert(`Sub-worker [${role}] finished (${res.status}) · run ${res.run_id}`, res.status === "completed" ? "ok" : "error");
      await loadRuns();
      inspectRun(res);
    } catch (err) {
      showAlert(`Delegation failed: ${err.message}`);
    }
  });

  $("#memory-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = ($("#memory-query")?.value || "").trim();
    if (!q) return;
    const list = $("#memory-results");
    list.replaceChildren(node("li", "muted", "Recalling…"));
    try {
      const res = await api("/api/memory/recall", { method: "POST", body: JSON.stringify({ session_id: state.sessionId, query: q, top_k: 10 }) });
      const items = Array.isArray(res?.memories) ? res.memories : [];
      list.replaceChildren();
      if (!items.length) return list.append(node("li", "muted", "No matching memories found."));
      for (const m of items) {
        const li = node("li", "wa-item");
        li.append(node("div", "wa-msg", m.summary || m.content || JSON.stringify(m)));
        li.append(node("div", "wa-foot", `${m.tier || "memory"} · score=${Number(m.score || 0).toFixed(2)}`));
        list.append(li);
      }
    } catch (err) {
      list.replaceChildren(node("li", "muted", `Recall error: ${err.message}`));
    }
  });

  $("#fact-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/memory/facts", {
      method: "POST",
      body: JSON.stringify({
        category: $("#fact-category").value.trim(),
        key: $("#fact-key").value.trim(),
        value: $("#fact-value").value.trim(),
      }),
    });
    $("#fact-key").value = "";
    $("#fact-value").value = "";
    loadMemoryPane();
  });

  $("#mic-btn")?.addEventListener("click", async () => {
    const btn = $("#mic-btn");
    if (state.mediaRecorder && state.mediaRecorder.state === "recording") {
      state.mediaRecorder.stop();
      btn.textContent = "MIC";
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      state.recordingChunks = [];
      const mr = new MediaRecorder(stream);
      mr.ondataavailable = (ev) => { if (ev.data.size) state.recordingChunks.push(ev.data); };
      mr.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(state.recordingChunks, { type: "audio/webm" });
        const reader = new FileReader();
        reader.onloadend = async () => {
          const b64 = String(reader.result || "").split(",")[1] || "";
          try {
            const stt = await api("/api/stt/transcribe", { method: "POST", body: JSON.stringify({ audio_b64: b64 }) });
            if (stt?.text) { $("#message").value = stt.text; $("#message").focus(); }
          } catch (err) {
            showAlert(`STT error: ${err.message}`);
          }
        };
        reader.readAsDataURL(blob);
      };
      mr.start();
      state.mediaRecorder = mr;
      btn.textContent = "STOP";
    } catch (err) {
      showAlert(`Microphone unavailable: ${err.message}`);
    }
  });
}

async function loadAutonomyPanels() {
  const hbBox = $("#hb-status-box");
  const hbList = $("#hb-alerts-list");
  const gqList = $("#gq-list");
  const evoBox = $("#evo-scorecard-box");
  const cronList = $("#cron-list");
  const [hbSt, hbAl, gqData, evoData, cronData] = await Promise.all([
    api("/api/heartbeat/status").catch(() => null),
    api("/api/heartbeat/alerts?limit=5").catch(() => null),
    api("/api/goals?limit=8").catch(() => null),
    api("/api/evolution/scorecard").catch(() => null),
    api("/api/crons").catch(() => null),
  ]);
  if (hbBox && hbSt) {
    const snap = hbSt.last_tick?.snapshot;
    hbBox.textContent = snap
      ? `Running=${hbSt.running} | RAM=${Number(snap.ram_percent).toFixed(1)}% | Downloads=${snap.downloads_files} | GitDirty=${snap.git_dirty_files}`
      : `Running=${hbSt.running} | Interval=${hbSt.interval_seconds}s (awaiting tick)`;
  }
  if (hbList && hbAl) {
    const alerts = hbAl.alerts || [];
    hbList.innerHTML = alerts.length
      ? alerts.map((a) => `<li><strong>[${a.severity}]</strong> ${a.kind}: ${a.message}</li>`).join("")
      : `<li class="muted">No recent alerts.</li>`;
  }
  if (gqList && gqData) {
    const goals = gqData.goals || [];
    gqList.innerHTML = goals.length
      ? goals.map((g) => {
          const canCancel = g.status === "queued" || g.status === "running";
          const btn = canCancel ? ` <button class="hud-btn ghost xs gq-cancel-btn" data-gid="${g.goal_id}" type="button">Cancel</button>` : "";
          return `<li><strong>[${g.status}]</strong> ${String(g.goal || "").slice(0, 60)}${btn}</li>`;
        }).join("")
      : `<li class="muted">No background goals queued.</li>`;
    gqList.querySelectorAll(".gq-cancel-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        await api(`/api/goals/${b.dataset.gid}/cancel`, { method: "POST" }).catch(() => null);
        loadAutonomyPanels();
      });
    });
  }
  if (evoBox && evoData) {
    const passPct = (Number(evoData.first_try_pass_rate || evoData.critic_recovery_rate || 0) * 100).toFixed(0);
    const retries = Number(evoData.avg_retries_per_task || 0).toFixed(2);
    evoBox.textContent = `Runs: ${evoData.total_runs ?? 0} | Pass: ${passPct}% | Retries/Task: ${retries} | Lessons: ${evoData.lessons_learned ?? evoData.wikiskill_lessons ?? 0} | Skills: ${evoData.skills_crystallized ?? evoData.skills_active ?? 0} | Blocked: ${evoData.rejected_candidates ?? 0}`;
  }
  if (cronList && cronData) {
    const jobs = cronData.jobs || [];
    cronList.innerHTML = jobs.length
      ? jobs.map((j) => {
          const st = j.enabled ? "ON" : "OFF";
          return `<li><strong>[${st}] ${j.job_id}</strong> <span class="muted">${j.schedule}</span> <button class="hud-btn ghost xs cron-run-btn" data-cid="${j.job_id}" type="button">Run</button> <button class="hud-btn ghost xs cron-tog-btn" data-cid="${j.job_id}" data-en="${!j.enabled}" type="button">${j.enabled ? "Pause" : "Enable"}</button></li>`;
        }).join("")
      : `<li class="muted">No cron jobs configured.</li>`;
    cronList.querySelectorAll(".cron-run-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        b.disabled = true;
        await api(`/api/crons/trigger/${encodeURIComponent(b.dataset.cid)}`, { method: "POST" }).catch(() => null);
        loadAutonomyPanels();
      });
    });
    cronList.querySelectorAll(".cron-tog-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        await api(`/api/crons/${encodeURIComponent(b.dataset.cid)}/toggle?enabled=${b.dataset.en}`, { method: "POST" }).catch(() => null);
        loadAutonomyPanels();
      });
    });
  }
}

async function loadChatHistory() {
  try {
    const data = await api(`/api/memory/history?session_id=${encodeURIComponent(state.sessionId)}&limit=30`);
    const turns = Array.isArray(data?.turns) ? data.turns : [];
    if (!turns.length) return;
    for (const t of turns) {
      if (t.user_input) {
        addChatBubble("user", t.user_input, { sent_at: t.timestamp });
      }
      if (t.assistant_response) {
        const meta = t.metadata || {};
        addChatBubble("assistant", t.assistant_response, {
          backend: meta.backend,
          thinking: meta.thinking || "",
          steps: Array.isArray(meta.steps) ? meta.steps : [],
          sent_at: t.timestamp,
        });
      }
    }
  } catch {}
}

async function bootData() {
  await Promise.allSettled([
    loadChatHistory(),
    loadModels(),
    loadSystemTelemetry(),
    loadEventsRecent(),
    loadWhatsAppStatus(),
    loadWhatsAppTrace(),
    loadRuns(),
    loadMemoryPane(),
    loadBriefAndSkills(),
    loadGepaStatus(),
    loadBiomimeticStatus(),
    loadAutonomyPanels(),
  ]);
}

function startClock() {
  const tick = () => {
    const d = new Date();
    const panel = $("#wa-xray-body");
    const current = state.waLivePending.get(panel?.dataset.key);
    if (current) {
      const elapsed = Math.max(0, Math.floor((d - new Date(current.sent_at)) / 1000));
      $("#xray-status").textContent = (current.run?.status || "processing").toUpperCase() + " · " + elapsed + "s";
    }
    const p = (n) => String(n).padStart(2, "0");
    if ($("#nav-clock")) $("#nav-clock").textContent = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  };
  tick();
  setInterval(tick, 1000);
}

document.addEventListener("DOMContentLoaded", () => {
  bindUI();
  $("#direct-chat-toggle")?.addEventListener("change", (ev) => {
    const lbl = $("#direct-chat-label");
    if (lbl) lbl.textContent = ev.target.checked ? "Direct Chat (Tools OFF)" : "Direct Chat";
  });
  $("#plan-only-toggle")?.addEventListener("change", (ev) => {
    const badge = $("#plan-readonly-badge");
    if (badge) badge.classList.toggle("hidden", !ev.target.checked);
  });
  $("#evo-run-now-btn")?.addEventListener("click", async () => {
    const evoBox = $("#evo-scorecard-box");
    if (evoBox) evoBox.textContent = "Running nightly evolution consolidation…";
    await api("/api/crons/trigger/nightly_evolution", { method: "POST" }).catch(() => null);
    await loadAutonomyPanels();
  });
  $("#hb-tick-btn")?.addEventListener("click", async () => {
    await api("/api/heartbeat/tick", { method: "POST" }).catch(() => null);
    loadAutonomyPanels();
  });
  $("#gq-refresh-btn")?.addEventListener("click", () => loadAutonomyPanels());
  $("#cron-refresh-btn")?.addEventListener("click", () => loadAutonomyPanels());
  $("#gq-enqueue-form")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const inp = $("#gq-goal-input");
    const val = (inp?.value || "").trim();
    if (!val) return;
    await api("/api/goals/enqueue", { method: "POST", body: JSON.stringify({ goal: val }) }).catch(() => null);
    if (inp) inp.value = "";
    loadAutonomyPanels();
  });
  $("#evo-mine-btn")?.addEventListener("click", async () => {
    const m = await api("/api/evolution/mine", { method: "POST" }).catch(() => null);
    await loadAutonomyPanels();
    const evoBox = $("#evo-scorecard-box");
    if (evoBox && m) evoBox.textContent += ` | Mined: ${m.total_mined} (train=${(m.train || []).length}, holdout=${(m.holdout || []).length})`;
  });
  startClock();
  async function startSession() {
    try {
      await api("/api/plugins");
    } catch {
      if (state.authRequired) {
        setWsBadge(false, "LOCKED");
        return;
      }
    }
    connectEventsWs();
    await bootData();
  }
  startSession();
  async function poll() {
    if (!document.hidden && !state.authRequired) {
      const requests = [loadSystemTelemetry()];
      if (state.activeView === "whatsapp") requests.push(loadWhatsAppTrace(), loadWhatsAppStatus());
      if (state.activeView === "system") requests.push(loadProcesses(), loadAutonomyPanels());
      await Promise.allSettled(requests);
    }
    setTimeout(poll, 5000);
  }
  setTimeout(poll, 5000);
});
