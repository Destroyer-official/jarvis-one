// JARVIS WhatsApp bridge (Baileys linked-device sidecar).
// Security posture (artifacts/whatsapp-security-plan.md §2.1/§2.4/§2.6):
// fail-closed gateway token, exact digits-only allowlist pre-filter,
// self-chat/groups opt-in only, forwarded flagged as data, dedup,
// kill switch, reconnect circuit breaker, ids/lengths-only logging.
import { createServer } from 'node:http';
import { appendFileSync, mkdirSync } from 'node:fs';
import { mkdir, rm } from 'node:fs/promises';
import { basename, dirname, join, resolve } from 'node:path';
import { liveMessages, canProbeAfterTimeout } from './live-messages.mjs';
import { fileURLToPath } from 'node:url';
import { createHash, timingSafeEqual } from 'node:crypto';
import makeWASocket, {
  DisconnectReason,
  fetchLatestBaileysVersion,
  useMultiFileAuthState,
} from '@whiskeysockets/baileys';
import QRCode from 'qrcode';
import qrcodeTerminal from 'qrcode-terminal';
import pino from 'pino';

const startedAt = Date.now();
const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, '..', '..');
const flag1 = (name) => process.env[name] === '1';

const BRIDGE_LOG_PATH = process.env.JARVIS_WHATSAPP_BRIDGE_LOG
  ? resolve(process.env.JARVIS_WHATSAPP_BRIDGE_LOG)
  : join(repoRoot, 'data', 'logs', 'whatsapp_bridge.log');
try { mkdirSync(dirname(BRIDGE_LOG_PATH), { recursive: true }); } catch { /* best-effort */ }
function _writeBridgeLog(line) {
  try { appendFileSync(BRIDGE_LOG_PATH, line + '\n', 'utf8'); } catch { /* best-effort */ }
}
function logInfo(msg) {
  const line = `[${new Date().toISOString()}] ${msg}`;
  console.log(line);
  _writeBridgeLog(line);
}
function logError(msg) {
  const line = `[${new Date().toISOString()}] ERROR ${msg}`;
  console.error(line);
  _writeBridgeLog(line);
}
const sha16 = (s) => createHash('sha256').update(String(s)).digest('hex').slice(0, 16);
const senderTag = (msisdn) => (msisdn ? `senderLast4=${msisdn.slice(-4)} senderHash=${sha16(msisdn)}` : 'sender=unresolved');
const msgTag = (chatId, messageId) => `msgHash=${sha16(`${chatId}|${messageId}`)}`;

// ---- config ---------------------------------------------------------------
const AUTH_DIR = process.env.JARVIS_WHATSAPP_AUTH_DIR
  ? resolve(process.env.JARVIS_WHATSAPP_AUTH_DIR)
  : join(repoRoot, 'artifacts', 'whatsapp', 'auth');
const QR_PNG_PATH = process.env.JARVIS_WHATSAPP_QR_PNG
  ? resolve(process.env.JARVIS_WHATSAPP_QR_PNG)
  : join(dirname(AUTH_DIR), 'qr.png'); // default: artifacts/whatsapp/qr.png

const GATEWAY_URL_RAW = process.env.JARVIS_WHATSAPP_GATEWAY_URL || 'http://127.0.0.1:8000/api/whatsapp/inbound';
let GATEWAY_URL = null;
let gatewayUrlOk = false;
try {
  GATEWAY_URL = new URL(GATEWAY_URL_RAW);
  gatewayUrlOk = ['127.0.0.1', 'localhost', '::1'].includes(GATEWAY_URL.hostname)
    && ['http:', 'https:'].includes(GATEWAY_URL.protocol);
} catch { gatewayUrlOk = false; }

// Token is mandatory for WhatsApp (§2.4): unset/short ⇒ never POST inbound.
const GATEWAY_TOKEN = process.env.JARVIS_GATEWAY_TOKEN || '';
const gatewayTokenConfigured = GATEWAY_TOKEN.length >= 32;
// Optional shared secret for the loopback control API (GET /status, POST /send).
// When set, both endpoints require `Authorization: Bearer <token>`; the
// JARVIS whatsapp_bridge plugin sends it from its `bridge_token` setting.
const BRIDGE_TOKEN = process.env.JARVIS_WHATSAPP_BRIDGE_TOKEN || '';
const bridgeTokenConfigured = BRIDGE_TOKEN.length > 0;

const DISABLED = flag1('JARVIS_WHATSAPP_DISABLE') || process.env.JARVIS_WHATSAPP_ENABLED === 'false';
const GROUPS_ENABLED = flag1('JARVIS_WHATSAPP_GROUPS');
const SELFCHAT_ENABLED = flag1('JARVIS_WHATSAPP_SELFCHAT');
const CONTROL_PORT = Number.parseInt(process.env.JARVIS_WHATSAPP_BRIDGE_PORT || '18082', 10);
const portOk = Number.isInteger(CONTROL_PORT) && CONTROL_PORT >= 1 && CONTROL_PORT <= 65535
  ? CONTROL_PORT : 18082;

const MAX_INBOUND_CHARS = 4096;
const MAX_SEND_CHUNK = 4000;
const GATEWAY_TIMEOUT_MS = (() => {
  const raw = Number.parseInt(process.env.JARVIS_WHATSAPP_GATEWAY_TIMEOUT_MS || '', 10);
  return Number.isInteger(raw) && raw > 0 ? raw : 300000;
})();
const DEDUP_WINDOW_MS = 10 * 60 * 1000;
const DEDUP_MAX = 1000;
const CIRCUIT_MAX_FAILURES = 10;
const CIRCUIT_WINDOW_MS = 10 * 60 * 1000;

// Digits-only E.164 normalisation: strip '+', spaces, dashes, parens,
// device suffix (':12'), and a leading '00' international prefix.
function normalizeMsisdn(raw) {
  if (raw == null) return null;
  let s = String(raw).trim();
  if (s.includes('@')) s = s.split('@')[0];
  if (s.includes(':')) s = s.split(':')[0];
  s = s.replace(/\D/g, '');
  if (s.startsWith('00')) s = s.slice(2);
  return s || null;
}
function msisdnFromJid(jid) {
  if (typeof jid !== 'string' || !jid.endsWith('@s.whatsapp.net')) return null;
  return normalizeMsisdn(jid);
}
function jidUserPart(jid) {
  if (typeof jid !== 'string' || !jid.includes('@')) return null;
  const user = jid.split('@')[0];
  return user.split(':')[0] || null;
}

const ALLOWLIST = new Set(
  (process.env.JARVIS_WHATSAPP_ALLOW || '')
    .split(',').map(normalizeMsisdn).filter(Boolean),
);

// ---- state ----------------------------------------------------------------
let sock = null;
let connected = false;
let meId = null;
let shuttingDown = false;
let loggedOut = false;
let circuitOpen = false;
let gatewayAuthFatal = false;
let reconnectTimer = null;
let backoffAttempt = 0;
let failureTimes = [];
let probing = false;

const dedup = new Map(); // key -> first-seen epoch ms, insertion ordered (LRU-ish)
const inflightDedup = new Set(); // prevent duplicate parallel POSTs while retries are in flight
function dedupCheckAndRecord(key) {
  const now = Date.now();
  for (const [k, t] of dedup) {
    if (now - t > DEDUP_WINDOW_MS) dedup.delete(k); else break;
  }
  if (dedup.has(key)) return true;
  dedup.set(key, now);
  while (dedup.size > DEDUP_MAX) dedup.delete(dedup.keys().next().value);
  return false;
}

function splitText(text, max = MAX_SEND_CHUNK) {
  const chunks = [];
  for (let i = 0; i < text.length; i += max) chunks.push(text.slice(i, i + max));
  return chunks;
}

// Pin Baileys 7.2.3 identity fields: remoteJidAlt / participantAlt
// (participantPn is only read defensively if a future version adds it).
function senderMsisdn(key, isGroup) {
  const candidates = isGroup
    ? [key.participantPn, key.participantAlt, key.participant]
    : [key.remoteJidAlt, key.remoteJid];
  for (const c of candidates) {
    const m = msisdnFromJid(c);
    if (m) return m;
  }
  return null;
}

function extractText(msg) {
  let content = msg?.message;
  for (let depth = 0; depth < 5 && content && typeof content === 'object'; depth++) {
    const inner = content.ephemeralMessage?.message
      || content.viewOnceMessage?.message
      || content.viewOnceMessageV2?.message
      || content.viewOnceMessageV2Extension?.message
      || content.deviceSentMessage?.message
      || content.editedMessage?.message
      || content.documentWithCaptionMessage?.message;
    if (inner && typeof inner === 'object') content = inner;
    else break;
  }
  if (!content || typeof content !== 'object') return { text: null, forwarded: false, quoted: false };
  let text = null;
  if (typeof content.extendedTextMessage?.text === 'string') text = content.extendedTextMessage.text;
  else if (typeof content.conversation === 'string') text = content.conversation;
  else if (typeof content.imageMessage?.caption === 'string') text = content.imageMessage.caption;
  else if (typeof content.videoMessage?.caption === 'string') text = content.videoMessage.caption;
  else if (typeof content.documentMessage?.caption === 'string') text = content.documentMessage.caption;
  let ci = content.extendedTextMessage?.contextInfo || null;
  if (!ci) {
    for (const v of Object.values(content)) {
      if (v && typeof v === 'object' && v.contextInfo) { ci = v.contextInfo; break; }
    }
  }
  const forwarded = ci?.isForwarded === true
    || (typeof ci?.forwardingScore === 'number' && ci.forwardingScore > 0);
  return { text, forwarded, quoted: !!ci?.quotedMessage };
}

async function sendChunks(chatId, text) {
  const chunks = splitText(text);
  for (const chunk of chunks) await sock.sendMessage(chatId, { text: chunk });
  return chunks.length;
}

// ---- inbound --------------------------------------------------------------
async function handleMessage(msg) {
  const key = msg?.key;
  if (!key?.remoteJid) return;
  const chatId = key.remoteJid;
  const messageId = key.id || '';
  const tag = msgTag(chatId, messageId);

  if (chatId === 'status@broadcast' || chatId.endsWith('@broadcast')) {
    logInfo(`drop decision=broadcast ${tag}`); return;
  }
  const isGroup = chatId.endsWith('@g.us');
  const isDM = chatId.endsWith('@s.whatsapp.net') || chatId.endsWith('@lid');
  if (!isGroup && !isDM) { logInfo(`drop decision=unsupported_chat_type ${tag}`); return; }
  if (isGroup && !GROUPS_ENABLED) { logInfo(`drop decision=group_disabled ${tag}`); return; }

  const { text, forwarded, quoted } = extractText(msg);
  if (!text || !text.trim()) { logInfo(`drop decision=no_text ${tag} len=0`); return; }
  if (text.length > MAX_INBOUND_CHARS) {
    logInfo(`drop decision=oversized ${tag} len=${text.length}`); return;
  }

  const myMsisdn = msisdnFromJid(meId);
  const selfJidMsisdn = msisdnFromJid(key.remoteJidAlt) || msisdnFromJid(chatId);
  const myUser = jidUserPart(meId);
  const chatUser = jidUserPart(chatId);
  const isSelfChat = !isGroup && !!myUser && !!chatUser
    && (chatUser === myUser || (!!myMsisdn && selfJidMsisdn === myMsisdn));

  let fromMsisdn = senderMsisdn(key, isGroup);
  if (key.fromMe) {
    if (isSelfChat && SELFCHAT_ENABLED) {
      fromMsisdn = myMsisdn || fromMsisdn;
      if (!fromMsisdn) { logInfo(`drop decision=no_identity_selfchat ${tag} len=${text.length}`); return; }
    } else {
      logInfo(`drop decision=${isSelfChat ? 'fromMe_selfchat_disabled' : 'fromMe'} ${tag} len=${text.length}`);
      return;
    }
  } else {
    if (!fromMsisdn) { logInfo(`drop decision=no_identity ${tag} len=${text.length}`); return; }
    if (!ALLOWLIST.has(fromMsisdn)) {
      // No reply to non-allowlisted senders (no oracle/amplification).
      logInfo(`drop decision=not_allowlisted ${tag} ${senderTag(fromMsisdn)} len=${text.length}`);
      return;
    }
  }

  if (DISABLED) { logError(`refuse decision=whatsapp_disabled ${tag} len=${text.length}`); return; }
  if (!gatewayTokenConfigured) {
    logError(`refuse decision=gateway_token_not_configured ${tag} ${senderTag(fromMsisdn)} len=${text.length}: JARVIS_GATEWAY_TOKEN unset or <32 chars; not POSTing inbound (fail-closed)`);
    return;
  }
  if (!gatewayUrlOk) { logError(`refuse decision=gateway_url_not_loopback ${tag} len=${text.length}`); return; }
  if (gatewayAuthFatal) { logError(`refuse decision=gateway_auth_fatal ${tag} len=${text.length}`); return; }

  const participantJid = isGroup
    ? (key.participantPn || key.participantAlt || key.participant || chatId)
    : (key.remoteJidAlt || chatId);
  if (!messageId) {
    logInfo(`drop decision=missing_message_id ${tag}`); return;
  }
  const dedupKey = `${chatId}|${participantJid}|${messageId}`;
  if (dedup.has(dedupKey) || inflightDedup.has(dedupKey)) {
    logInfo(`drop decision=duplicate ${tag} len=${text.length}`); return;
  }
  inflightDedup.add(dedupKey);
  try {

  const tsNum = Number(msg.messageTimestamp);
  const timestamp = Number.isFinite(tsNum) && tsNum > 0
    ? new Date(tsNum * 1000).toISOString() : new Date().toISOString();
  const payload = {
    from: fromMsisdn, chatId, text, messageId, timestamp,
    forwarded, quoted, group: isGroup,
  };
  logInfo(`forward ${tag} ${senderTag(fromMsisdn)} len=${text.length} forwarded=${forwarded} quoted=${quoted} group=${isGroup}`);

  const RETRY_DELAYS_MS = [0, 1500, 3500, 6500];
  let res = null;
  let lastErr = '';
  for (let attempt = 0; attempt < RETRY_DELAYS_MS.length; attempt++) {
    if (RETRY_DELAYS_MS[attempt] > 0) {
      await new Promise((r) => setTimeout(r, RETRY_DELAYS_MS[attempt]));
    }
    try {
      res = await fetch(GATEWAY_URL, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${GATEWAY_TOKEN}`,
        },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(GATEWAY_TIMEOUT_MS),
        redirect: 'error',
      });
    } catch (err) {
      lastErr = err?.message || String(err);
      logError(`gateway POST attempt=${attempt + 1}/${RETRY_DELAYS_MS.length} failed ${tag} len=${text.length}: ${lastErr}`);
      res = null;
      // Do not retry after a client-side request timeout: the gateway already received the message
      // and is executing it, so retrying would only hit server-side deduplication and drop the reply.
      if (err?.name === 'TimeoutError' || err?.name === 'AbortError') {
        break;
      }
      continue;
    }
    if (res.status === 401 || res.status === 403) {
      gatewayAuthFatal = true;
      logError(`gateway auth rejected (HTTP ${res.status}) ${tag}: fatal config error, refusing further POSTs until restart; fix JARVIS_GATEWAY_TOKEN`);
      return;
    }
    if (res.status === 502 || res.status === 503 || res.status === 504) {
      lastErr = `HTTP ${res.status}`;
      logError(`gateway transient ${lastErr} attempt=${attempt + 1}/${RETRY_DELAYS_MS.length} ${tag} len=${text.length}`);
      res = null;
      continue;
    }
    break;
  }

  if (!res) {
    logError(`gateway unreachable after retries ${tag} len=${text.length}: ${lastErr}`);
    if (sock && connected) {
      try { await sendChunks(chatId, 'JARVIS gateway is restarting or temporarily unreachable — please resend in a moment.'); }
      catch (err) { logError(`fallback reply send failed ${tag}: ${err?.message || err}`); }
    }
    return;
  }
  if (!res.ok) {
    logError(`gateway HTTP ${res.status} ${tag} len=${text.length}`);
    if (sock && connected) {
      try { await sendChunks(chatId, `JARVIS gateway returned HTTP ${res.status}; please check the console logs.`); }
      catch (err) { logError(`error reply send failed ${tag}: ${err?.message || err}`); }
    }
    return;
  }
  // Record dedup ONLY after the gateway accepts the message so transient failures can recover.
  dedupCheckAndRecord(dedupKey);

  let data = {};
  try { data = await res.json(); } catch { data = {}; }
  const actionsCount = Array.isArray(data?.actions) ? data.actions.length : 0;
  const reply = typeof data?.reply === 'string' && data.reply.trim() ? data.reply : null;
  let replyLen = 0;
  let chunks = 0;
  if (reply && sock && connected) {
    replyLen = reply.length;
    try { chunks = await sendChunks(chatId, reply); }
    catch (err) { logError(`reply send failed ${tag}: ${err?.message || err}`); }
  }
  logInfo(`gateway_ok ${tag} ${senderTag(fromMsisdn)} len=${text.length} forwarded=${forwarded} replyLen=${replyLen} replyChunks=${chunks} actions=${actionsCount}`);
  } finally {
    inflightDedup.delete(dedupKey);
  }
}

async function onMessagesUpsert(event) {
  for (const msg of liveMessages(event)) {
    try { await handleMessage(msg); }
    catch (err) {
      const k = msg?.key;
      logError(`message handling failed ${k?.remoteJid ? msgTag(k.remoteJid, k.id || '') : 'msgHash=unknown'}: ${err?.message || err}`);
    }
  }
}

// ---- WhatsApp connection / reconnect --------------------------------------
function jitteredBackoffMs(attempt) {
  const cap = Math.min(60000, 1000 * 2 ** attempt);
  return Math.floor(cap / 2 + Math.random() * (cap / 2));
}

function scheduleReconnect(reason, { fixedDelayMs = null, countFailure = true } = {}) {
  if (shuttingDown || DISABLED || loggedOut || circuitOpen || reconnectTimer) return;
  const now = Date.now();
  if (probing) {
    probing = false;
    circuitOpen = true;
    logError('Recovery probe failed. Reconnect paused until manual restart.');
    return;
  }
  if (countFailure) {
    failureTimes = failureTimes.filter((failure) => now - failure.time < CIRCUIT_WINDOW_MS);
    failureTimes.push({ time: now, reason });
    if (failureTimes.length >= CIRCUIT_MAX_FAILURES) {
      circuitOpen = true;
      if (canProbeAfterTimeout(failureTimes, gatewayAuthFatal)) {
        logError('Network timeout circuit open. One connection probe scheduled in 15 minutes.');
        reconnectTimer = setTimeout(() => {
          reconnectTimer = null;
          if (shuttingDown || DISABLED || loggedOut || gatewayAuthFatal || connected) return;
          probing = true;
          circuitOpen = false;
          void startSocket();
        }, 15 * 60 * 1000);
      } else {
        logError('Reconnect circuit open. Resolve the cause before manual restart.');
      }
      try { sock?.ws?.close(); } catch { /* socket already down */ }
      return;
    }
  }
  let delayMs;
  if (fixedDelayMs != null) delayMs = fixedDelayMs;
  else { delayMs = jitteredBackoffMs(backoffAttempt); backoffAttempt += 1; }
  logInfo(`reconnect scheduled reason=${reason} delayMs=${delayMs} attempt=${backoffAttempt} failures10m=${failureTimes.length}`);
  reconnectTimer = setTimeout(() => { reconnectTimer = null; void startSocket(); }, delayMs);
}

async function onConnectionUpdate({ connection, qr, lastDisconnect }) {
  if (qr && !DISABLED && !circuitOpen && !shuttingDown) {
    logInfo(`QR pairing received: scan it with the WhatsApp app (Settings > Linked devices) or open ${QR_PNG_PATH}. Anyone who scans this owns the number; never share it.`);
    try { qrcodeTerminal.generate(qr, { small: true }); } catch (err) { logError(`QR terminal render failed: ${err?.message || err}`); }
    try {
      await QRCode.toFile(QR_PNG_PATH, qr, { width: 512, margin: 2 });
      logInfo(`QR PNG saved to ${QR_PNG_PATH}`);
    } catch (err) { logError(`QR PNG save failed: ${err?.message || err}`); }
  }
  if (connection === 'open') {
    connected = true;
    probing = false;
    circuitOpen = false;
    loggedOut = false;
    backoffAttempt = 0;
    failureTimes = [];
    meId = sock?.user?.id || null;
    const myMsisdn = msisdnFromJid(meId);
    logInfo(`WhatsApp connected ${senderTag(myMsisdn)}`);
    try { await rm(QR_PNG_PATH, { force: true }); } catch { /* stale QR cleanup is best-effort */ }
  }
  if (connection === 'close') {
    connected = false;
    if (shuttingDown) return;
    const statusCode = lastDisconnect?.error?.output?.statusCode
      ?? lastDisconnect?.error?.statusCode ?? null;
    if (statusCode === DisconnectReason.loggedOut) {
      loggedOut = true;
      logError('WhatsApp logged out (401): NOT reconnecting. On the phone: Linked devices > log out the old session, then delete the auth dir and restart the bridge to re-pair.');
      return;
    }
    if (statusCode === DisconnectReason.restartRequired) {
      logInfo('WhatsApp restart required (515); reconnecting shortly');
      scheduleReconnect('restartRequired', { fixedDelayMs: 1000, countFailure: false });
      return;
    }
    scheduleReconnect(`close_${statusCode ?? 'unknown'}`);
  }
}

async function startSocket() {
  if (shuttingDown || DISABLED || circuitOpen || loggedOut) return;
  try {
    await mkdir(AUTH_DIR, { recursive: true });
    await mkdir(dirname(QR_PNG_PATH), { recursive: true });
    const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
    let version;
    try { ({ version } = await fetchLatestBaileysVersion()); }
    catch (err) { logError(`fetchLatestBaileysVersion failed, using library default: ${err?.message || err}`); }
    sock = makeWASocket({
      auth: state,
      connectTimeoutMs: 45000,
      logger: pino({ level: 'silent' }),
      ...(version ? { version } : {}),
    });
    sock.ev.on('creds.update', saveCreds);
    const current = sock;
    sock.ev.on('connection.update', update => {
      if (current === sock && !shuttingDown) return onConnectionUpdate(update);
    });
    sock.ev.on('messages.upsert', event => { if (current === sock && !shuttingDown) return onMessagesUpsert(event); });
    logInfo('WhatsApp socket starting (awaiting pairing/connection)');
  } catch (err) {
    logError(`socket start failed: ${err?.message || err}`);
    scheduleReconnect('start_failed');
  }
}

// ---- control HTTP server (loopback only) ----------------------------------
function sendJson(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, { 'Content-Type': 'application/json' });
  res.end(body);
}
function readBody(req, maxBytes = 1_000_000) {
  return new Promise((resolveBody, rejectBody) => {
    const chunks = [];
    let total = 0;
    req.on('data', (c) => {
      total += c.length;
      if (total > maxBytes) { rejectBody(new Error('body_too_large')); req.destroy(); return; }
      chunks.push(c);
    });
    req.on('end', () => resolveBody(Buffer.concat(chunks).toString('utf8')));
    req.on('error', rejectBody);
  });
}
function normalizeSendTo(to) {
  if (typeof to !== 'string') return null;
  const t = to.trim();
  if (t.endsWith('@s.whatsapp.net')) {
    const digits = normalizeMsisdn(t);
    return digits ? `${digits}@s.whatsapp.net` : null;
  }
  if (/^\+?[\d\s\-()]+$/.test(t)) {
    const digits = normalizeMsisdn(t);
    return digits ? `${digits}@s.whatsapp.net` : null;
  }
  return null;
}

function controlAuthorized(req) {
  if (!bridgeTokenConfigured) return true;
  const presented = String(req.headers.authorization || '');
  const expected = `Bearer ${BRIDGE_TOKEN}`;
  const a = Buffer.from(presented);
  const b = Buffer.from(expected);
  if (a.length !== b.length) return false;
  return timingSafeEqual(a, b);
}

const server = createServer(async (req, res) => {
  try {
    const url = new URL(req.url || '/', 'http://127.0.0.1');
    if ((req.method === 'GET' || req.method === 'POST')
        && (url.pathname === '/status' || url.pathname === '/send')
        && !controlAuthorized(req)) {
      sendJson(res, 401, { error: 'unauthorized' });
      return;
    }
    if (req.method === 'GET' && url.pathname === '/status') {
      sendJson(res, 200, {
        connected,
        me: meId,
        uptime: Math.floor((Date.now() - startedAt) / 1000),
        gateway_token_configured: gatewayTokenConfigured,
        gateway_auth_failed: gatewayAuthFatal,
        disabled: DISABLED,
        circuit_open: circuitOpen,
        allowlist_count: ALLOWLIST.size,
        groups_enabled: GROUPS_ENABLED,
        selfchat_enabled: SELFCHAT_ENABLED,
      });
      return;
    }
    if (req.method === 'POST' && url.pathname === '/send') {
      if (DISABLED) { sendJson(res, 503, { error: 'whatsapp_disabled' }); return; }
      let body;
      try { body = JSON.parse(await readBody(req)); }
      catch { sendJson(res, 400, { error: 'invalid_json' }); return; }
      const jid = normalizeSendTo(body?.to);
      if (!jid) { sendJson(res, 400, { error: 'invalid_to' }); return; }
      const hasFile = typeof body?.fileBase64 === 'string' && body.fileBase64.length > 0
        && typeof body?.fileName === 'string' && body.fileName.trim().length > 0;
      const hasText = typeof body?.text === 'string' && body.text.trim().length > 0;
      if (!hasFile && !hasText) {
        sendJson(res, 400, { error: 'invalid_text' }); return;
      }
      if (!connected || !sock) { sendJson(res, 503, { error: 'not_connected' }); return; }
      try {
        if (hasFile) {
          const buf = Buffer.from(body.fileBase64, 'base64');
          const safeName = basename(body.fileName.trim()) || 'file.bin';
          const mime = (typeof body?.mimetype === 'string' && body.mimetype.trim())
            ? body.mimetype.trim() : 'application/octet-stream';
          const payload = { document: buf, mimetype: mime, fileName: safeName };
          if (hasText) payload.caption = body.text.trim();
          await sock.sendMessage(jid, payload);
          logInfo(`control_send_file ${senderTag(normalizeMsisdn(jid))} bytes=${buf.length}`);
          sendJson(res, 200, { ok: true, to: jid, kind: 'document', bytes: buf.length, fileName: safeName });
          return;
        }
        const chunks = await sendChunks(jid, body.text);
        logInfo(`control_send ${senderTag(normalizeMsisdn(jid))} len=${body.text.length} chunks=${chunks}`);
        sendJson(res, 200, { ok: true, to: jid, chunks });
      } catch (err) {
        logError(`control_send failed ${senderTag(normalizeMsisdn(jid))}: ${err?.message || err}`);
        sendJson(res, 502, { error: 'send_failed' });
      }
      return;
    }
    sendJson(res, 404, { error: 'not_found' });
  } catch (err) {
    logError(`control server error: ${err?.message || err}`);
    if (!res.headersSent) sendJson(res, 500, { error: 'internal_error' });
  }
});
server.on('error', (err) => logError(`control server error: ${err?.message || err}`));

// ---- shutdown -------------------------------------------------------------
async function shutdown(signal) {
  if (shuttingDown) return;
  shuttingDown = true;
  logInfo(`received ${signal}; shutting down`);
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
  const force = setTimeout(() => process.exit(0), 5000);
  try { if (sock) await sock.end(undefined); } catch { /* already closed */ }
  server.close(() => { clearTimeout(force); process.exit(0); });
}
process.on('SIGINT', () => { void shutdown('SIGINT'); });
process.on('SIGTERM', () => { void shutdown('SIGTERM'); });

// ---- startup --------------------------------------------------------------
logInfo(`jarvis-whatsapp-bridge starting node=${process.version} pid=${process.pid}`);
logInfo(`authDir=${AUTH_DIR} qrPng=${QR_PNG_PATH}`);
logInfo(`gatewayUrl=${gatewayUrlOk ? GATEWAY_URL.toString() : `${GATEWAY_URL_RAW} (INVALID: must be loopback http/https)`}`);
logInfo(`control http://127.0.0.1:${portOk} (GET /status, POST /send)`);
logInfo(`flags disabled=${DISABLED} groups=${GROUPS_ENABLED} selfchat=${SELFCHAT_ENABLED} allowlistCount=${ALLOWLIST.size} gatewayTokenConfigured=${gatewayTokenConfigured} bridgeTokenConfigured=${bridgeTokenConfigured}`);
if (GATEWAY_TOKEN && !gatewayTokenConfigured) {
  logError('JARVIS_GATEWAY_TOKEN is set but <32 chars; treated as not configured (fail-closed, §2.4).');
}
if (!gatewayTokenConfigured) {
  logError('JARVIS_GATEWAY_TOKEN unset/short: bridge will REFUSE to POST inbound to the gateway (fail-closed). Set a >=32-char token in both gateway and bridge env, then restart both.');
}
if (!gatewayUrlOk) {
  logError('Gateway URL rejected: host must be loopback (127.0.0.1/localhost/::1). Inbound POSTs refused.');
}
if (ALLOWLIST.size === 0 && !SELFCHAT_ENABLED) {
  logInfo('allowlist empty and self-chat off: all inbound will be dropped (deny-all)');
}
server.listen(portOk, '127.0.0.1', () => logInfo(`control server listening on http://127.0.0.1:${portOk}`));

if (DISABLED) {
  logError('KILL SWITCH ON (JARVIS_WHATSAPP_DISABLE=1 or JARVIS_WHATSAPP_ENABLED=false): refusing WhatsApp connections; /send returns 503. Unset it and restart to re-enable.');
} else {
  await startSocket();
}
