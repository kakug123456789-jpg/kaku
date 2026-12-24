/**
 * KAKU Mission Control — Advanced Frontend Controller (ES Module)
 * Features:
 * - True token-by-token SSE streaming (/api/chat/stream) + AbortController Stop
 * - Persistent multi-thread history sidebar (New Chat, Switch, Rename, Delete, Export .md)
 * - Claude/ChatGPT-style Live Canvas Artifacts drawer (Source editor + sandboxed Preview + Download)
 * - Universal Composer Attachments (text/code docs in any mode + image/audio in Mode 3)
 * - Message actions: Copy, Read Aloud, Regenerate, Edit & Resend
 * - Progressive 4-mode rail, Alt+1..4 hotkeys, Ctrl+K Command Palette (searches modes + threads)
 */

import { icon } from "./icons.js";
import { escapeHtml, renderMarkdown } from "./markdown.js";

const MODE_GROUPS = [
  { label: "Modes", ids: [1, 2, 3, 4] },
];

const MODE_STARTERS = {
  1: [
    ["Summarize my day", "Plan focused study blocks cleanly"],
    ["Draft an executive email", "Concise, authoritative phrasing"],
    ["Explain CAP theorem", "Crisp text-only conceptual breakdown"],
    ["Build an HTML landing card", "Preview live in the Canvas drawer"],
  ],
  2: [
    ["Hello KAKU, let's talk", "Natural real-time English voice"],
    ["List running apps", "Inspect active desktop windows"],
    ["Check system status", "CPU, RAM, and battery snapshot"],
    ["Show my project files", "Read-only local file browser"],
  ],
  3: [
    ["Explain transformers", "Grounded live web synthesis"],
    ["Inspect a diagram", "Drop an image or lecture clip above"],
    ["Prove Master Theorem", "Auto-routes to DeepSeek-R1 trace"],
    ["Derive backprop gradients", "Step-by-step first-principles math"],
  ],
  4: [
    ["Scaffold FastAPI AI app", "Create & edit project templates"],
    ["Build interactive HTML timer", "Live preview right in Canvas"],
    ["Audit directory layout", "Safety-gated autonomous tasks"],
    ["Review & refactor my code", "Workspace read/write editing"],
  ],
};

const LANG_EXT = {
  python: "py", py: "py", javascript: "js", js: "js", typescript: "ts", ts: "ts",
  html: "html", htm: "html", svg: "svg", css: "css", json: "json", yaml: "yaml",
  yml: "yml", java: "java", cpp: "cpp", c: "c", go: "go", rust: "rs", rs: "rs",
  sql: "sql", bash: "sh", sh: "sh", markdown: "md", md: "md", xml: "xml",
};

const SLASH_COMMANDS = [
  { cmd: "/study", desc: "Switch to Scholar & research topic", run: async (arg) => { await selectMode(3); if (arg) sendMessage(arg); } },
  { cmd: "/prove", desc: "DeepSeek-R1 step-by-step proof / derivation", run: async (arg) => { await selectMode(3); sendMessage(arg ? `Prove step by step: ${arg}` : "Prove the key theorem for our current topic step by step."); } },
  { cmd: "/code", desc: "Switch to Builder (Code Studio)", run: async (arg) => { await selectMode(4); if (arg) sendMessage(arg); } },
  { cmd: "/voice", desc: "Switch to Assistant (Voice)", run: async (arg) => { await selectMode(2); if (arg) sendMessage(arg); } },
  { cmd: "/lock", desc: "Switch to Lockdown (Private text)", run: async () => { await selectMode(1); } },
  { cmd: "/summarize", desc: "Summarize our thread in tight bullets", run: () => sendMessage("Summarize this conversation in crisp key bullets and action items.") },
  { cmd: "/quiz", desc: "5 active-recall quiz questions on last topic", run: () => sendMessage("Create 5 concise active-recall quiz questions on our last topic with answers tucked at the end.") },
  { cmd: "/canvas", desc: "Open the Live Canvas drawer", run: () => { toggleInspector(true); switchInspectorTab("canvas"); } },
  { cmd: "/new", desc: "Start a fresh conversation thread", run: () => startNewChat() },
  { cmd: "/heal", desc: "Run Vitals Self-Heal & DB backup", run: () => { toggleInspector(true); switchInspectorTab("vitals"); } },
];

function getFollowUpSuggestions(modeId, replyText) {
  const txt = String(replyText || "").trim();
  if (!txt || txt.length < 40) return [];
  const hasCode = /```/.test(txt);
  if (hasCode) {
    return ["Add error handling & edge cases", "Write unit tests for this", "Explain line by line"];
  }
  if (modeId === 3) {
    return ["Give a concrete example", "Quiz me on this", "Explain more simply"];
  }
  if (modeId === 4) {
    return ["Review trade-offs", "Generate test cases", "Refactor to be cleaner"];
  }
  return ["Summarize in 3 bullets", "Go deeper with an example"];
}

const state = {
  modes: [],
  activeMode: null,
  status: null,
  sessions: [],
  threadFilter: "",
  activeSessionId: "",
  responseStyle: (() => { try { return localStorage.getItem("kaku_response_style") || "balanced"; } catch { return "balanced"; } })(),
  slashMatches: [],
  slashIndex: 0,
  ws: null,
  busy: false,
  speaking: false,
  abortCtrl: null,
  lastUserPrompt: "",
  inspectorOpen: false,
  inspectorTab: "canvas",
  canvas: { lang: "html", code: "", view: "source" },
  mediaPayload: null,
  docAttachment: null, // { name, text }
  lastSparkLevel: 0.08,
  paletteItems: [],
  paletteIndex: 0,
  chatModels: [],
  backgroundModels: [],
  modelPopoverOpen: false,
  modelPopoverModeId: 1,
  currentFilesDir: "",
};

const $ = (id) => document.getElementById(id);

function showToast(message, kind = "info") {
  const stack = $("toast-stack");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  stack.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 200ms ease";
    setTimeout(() => el.remove(), 220);
  }, 3000);
}

function formatUptime(seconds) {
  const s = Math.max(0, Math.floor(seconds || 0));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

function modeAccentClass(mode) {
  if (mode.id === 3) return "study";
  if (mode.id === 4) return "warn";
  return "";
}

function scrollChatBottom(force = false) {
  const scroller = $("chat-scroll");
  if (!scroller) return;
  const dist = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
  if (force || dist < 160) scroller.scrollTop = scroller.scrollHeight;
}

function updateEmptyState() {
  const feed = $("chat-container");
  const existing = $("empty-state");
  if (feed.querySelectorAll(".msg").length > 0) {
    if (existing) existing.remove();
    return;
  }
  const mode = state.activeMode || {
    id: 1,
    short_name: "Text Lockdown",
    description: "Select a cognitive mode from the rail or ask KAKU anything.",
    primary_model: "llama3.2:3b",
  };
  const starters = MODE_STARTERS[mode.id] || MODE_STARTERS[1];
  const html = `
    <div class="empty-state" id="empty-state">
      <div class="empty-crest">${icon("brand", 24)}</div>
      <div>
        <h1 class="empty-title">${escapeHtml(mode.short_name || mode.name)}</h1>
        <p class="empty-desc">${escapeHtml(mode.description)}</p>
      </div>
      <div class="starter-grid">
        ${starters
          .map(
            ([title, sub]) => `
          <button type="button" class="starter-card" data-prompt="${escapeHtml(title)}">
            <span class="starter-card-title">${escapeHtml(title)}</span>
            <span class="starter-card-sub">${escapeHtml(sub)}</span>
          </button>`
          )
          .join("")}
      </div>
    </div>`;
  if (existing) existing.outerHTML = html;
  else feed.insertAdjacentHTML("beforeend", html);

  feed.querySelectorAll(".starter-card").forEach((btn) => {
    btn.addEventListener("click", () => {
      const prompt = btn.getAttribute("data-prompt");
      if (state.activeMode?.id === 3 && prompt.includes("Inspect")) {
        $("media-file-input")?.click();
        return;
      }
      sendMessage(prompt);
    });
  });
}

function wireCodeBlocks(containerEl) {
  containerEl.querySelectorAll("[data-copy-code]").forEach((btn) => {
    if (btn.dataset.wired) return;
    btn.dataset.wired = "1";
    btn.addEventListener("click", async () => {
      const codeEl = btn.closest(".code-block")?.querySelector("code");
      if (!codeEl) return;
      try {
        await navigator.clipboard.writeText(codeEl.textContent || "");
        btn.textContent = "Copied";
        setTimeout(() => (btn.textContent = "Copy"), 1200);
      } catch {
        showToast("Clipboard unavailable", "error");
      }
    });
  });

  containerEl.querySelectorAll("[data-open-canvas]").forEach((btn) => {
    if (btn.dataset.wired) return;
    btn.dataset.wired = "1";
    btn.addEventListener("click", () => {
      const block = btn.closest(".code-block");
      const code = block?.querySelector("code")?.textContent || "";
      const lang = (block?.getAttribute("data-code-lang") || "text").toLowerCase();
      openInCanvas(code, lang);
    });
  });
}

function appendSystemEvent(text) {
  const feed = $("chat-container");
  const el = document.createElement("div");
  el.className = "msg system";
  el.innerHTML = `<div class="msg-bubble">${escapeHtml(text)}</div>`;
  feed.appendChild(el);
  updateEmptyState();
  scrollChatBottom();
}

function appendUserMessage(text) {
  const feed = $("chat-container");
  const el = document.createElement("div");
  el.className = "msg user";
  const timeStr = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  el.innerHTML = `
    <div class="msg-bubble">${escapeHtml(text)}</div>
    <div class="msg-meta-footer">
      <span>${timeStr}</span>
      <button type="button" class="msg-copy-btn" data-edit-msg="1" title="Edit and resend">${icon("edit", 11)}<span>Edit</span></button>
    </div>`;
  el.querySelector("[data-edit-msg]")?.addEventListener("click", () => {
    const input = $("composer-input");
    input.value = text;
    autoResizeComposer();
    input.focus();
  });
  feed.appendChild(el);
  updateEmptyState();
  scrollChatBottom(true);
}

function safeHttpUrl(raw) {
  const s = String(raw || "").trim();
  return /^https?:\/\//i.test(s) ? escapeHtml(s) : "";
}

function buildSourcesHtml(sources) {
  if (!Array.isArray(sources) || !sources.length) return "";
  return `<div class="sources-strip">${sources
    .slice(0, 6)
    .map((s) => {
      const title = escapeHtml(s.title || s.url || "Source");
      const url = safeHttpUrl(s.url);
      return url
        ? `<a class="source-chip" href="${url}" target="_blank" rel="noopener noreferrer">${icon("link", 11)}<span>${title}</span></a>`
        : `<span class="source-chip">${icon("book", 11)}<span>${title}</span></span>`;
    })
    .join("")}</div>`;
}

function buildThinkingHtml(thinking) {
  if (!thinking || !String(thinking).trim()) return "";
  return `
    <details class="reasoning-trace">
      <summary>${icon("brain", 13)} Reasoning Trace</summary>
      <div class="reasoning-body">${escapeHtml(thinking)}</div>
    </details>`;
}

function createStreamingAssistantMessage() {
  const feed = $("chat-container");
  const el = document.createElement("div");
  el.className = "msg assistant";
  const modelName = state.activeMode?.primary_model || "local";
  el.innerHTML = `
    <div class="msg-role-row">
      <span class="msg-role">KAKU</span>
      <span class="msg-model-tag">${escapeHtml(modelName)}</span>
    </div>
    <div class="msg-bubble">
      <div class="stream-thinking"></div>
      <div class="md stream-body"><span class="stream-caret"></span></div>
      <div class="stream-sources"></div>
    </div>
    <div class="options-row stream-options"></div>
    <div class="msg-meta-footer stream-footer"></div>`;
  feed.appendChild(el);
  updateEmptyState();
  scrollChatBottom(true);
  return el;
}

function finalizeAssistantElement(el, text, meta = {}) {
  const modelName = meta.model || state.activeMode?.primary_model || "local";
  const latencyStr = meta.latency_ms ? `${Math.round(meta.latency_ms)} ms` : "";
  const timeStr = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

  const tag = el.querySelector(".msg-model-tag");
  if (tag) tag.textContent = modelName;
  if (text && !meta.fromHistory) state.lastAssistantReply = String(text);

  const thinkSlot = el.querySelector(".stream-thinking");
  if (thinkSlot) thinkSlot.innerHTML = buildThinkingHtml(meta.thinking);

  const mdSlot = el.querySelector(".stream-body");
  if (mdSlot) {
    mdSlot.innerHTML = renderMarkdown(text || "Ready.");
    wireCodeBlocks(mdSlot);
  }

  const srcSlot = el.querySelector(".stream-sources");
  if (srcSlot) srcSlot.innerHTML = buildSourcesHtml(meta.sources);

  const optSlot = el.querySelector(".stream-options");
  if (optSlot) {
    if (Array.isArray(meta.options) && meta.options.length > 0) {
      optSlot.innerHTML = meta.options
        .map((opt) => `<button type="button" class="option-chip" data-opt="${escapeHtml(opt)}">${escapeHtml(opt)}</button>`)
        .join("");
      optSlot.querySelectorAll(".option-chip").forEach((btn) => {
        btn.addEventListener("click", () => sendMessage(btn.getAttribute("data-opt")));
      });
    } else if (!meta.fromHistory) {
      const suggestions = getFollowUpSuggestions(state.activeMode?.id, text);
      if (suggestions.length) {
        optSlot.innerHTML = suggestions
          .map((s) => `<button type="button" class="followup-chip" data-follow="${escapeHtml(s)}">${icon("spark", 10)}<span>${escapeHtml(s)}</span></button>`)
          .join("");
        optSlot.querySelectorAll(".followup-chip").forEach((btn) => {
          btn.addEventListener("click", () => {
            if (!state.busy) sendMessage(btn.getAttribute("data-follow"));
          });
        });
      } else {
        optSlot.innerHTML = "";
      }
    } else {
      optSlot.innerHTML = "";
    }
  }

  const footer = el.querySelector(".stream-footer");
  if (footer) {
    const wordCount = String(text || "").trim() ? String(text).trim().split(/\s+/).length : 0;
    footer.innerHTML = `
      <span>${timeStr}</span>
      ${wordCount ? `<span>${wordCount}w</span>` : ""}
      ${latencyStr ? `<span>${latencyStr}</span>` : ""}
      <button type="button" class="msg-copy-btn" data-copy-reply="1" title="Copy response">${icon("copy", 11)}<span>Copy</span></button>
      <button type="button" class="msg-copy-btn" data-speak-reply="1" title="Read aloud">${icon("volume", 11)}<span>Speak</span></button>
      <button type="button" class="msg-copy-btn" data-regen-reply="1" title="Regenerate response">${icon("rotate", 11)}<span>Retry</span></button>`;
    footer.querySelector("[data-copy-reply]")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      try {
        await navigator.clipboard.writeText(String(text || ""));
        btn.querySelector("span").textContent = "Copied";
        setTimeout(() => {
          const s = btn.querySelector("span");
          if (s) s.textContent = "Copy";
        }, 1200);
      } catch {
        showToast("Clipboard unavailable", "error");
      }
    });
    footer.querySelector("[data-speak-reply]")?.addEventListener("click", () => speakText(text));
    footer.querySelector("[data-regen-reply]")?.addEventListener("click", () => {
      if (state.lastUserPrompt && !state.busy) sendMessage(state.lastUserPrompt);
    });
  }
  scrollChatBottom();
}

function appendAssistantMessage(text, meta = {}) {
  const el = createStreamingAssistantMessage();
  finalizeAssistantElement(el, text, meta);
}

async function speakText(text) {
  if (!text || !String(text).trim()) return;
  setSpeaking(true);
  const { ok, data } = await fetchJson("/api/audio/speak", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: String(text).slice(0, 12000) }),
  });
  if (!ok) {
    setSpeaking(false);
    showToast(data.error || "Speaker unavailable in current mode", "error");
  }
}

/* ============================================================================
   Sessions & Threads
   ============================================================================ */
async function loadSessions() {
  const { ok, data } = await fetchJson("/api/sessions");
  if (!ok) return;
  state.sessions = data.sessions || [];
  state.activeSessionId = data.active_session_id || state.activeSessionId;
  renderThreads();
}

function renderThreads() {
  const el = $("thread-list");
  if (!el) return;
  const q = (state.threadFilter || "").trim().toLowerCase();
  const visible = q ? state.sessions.filter((s) => String(s.title || "").toLowerCase().includes(q)) : state.sessions;
  if (!visible.length) {
    el.innerHTML = `<div class="ctx-note" style="padding:4px 8px;">${q ? "No matching threads" : "No saved chats yet"}</div>`;
    return;
  }
  el.innerHTML = visible
    .map(
      (s) => `
      <div class="thread-row ${s.session_id === state.activeSessionId ? "active" : ""} ${s.pinned ? "pinned" : ""}" data-sid="${escapeHtml(s.session_id)}" title="Click to open · Double-click to rename">
        ${icon(s.pinned ? "pin" : "message", 12)}
        <span class="thread-title">${escapeHtml(s.title)}</span>
        <button type="button" class="thread-pin-btn ${s.pinned ? "is-pinned" : ""}" data-pin-sid="${escapeHtml(s.session_id)}" title="${s.pinned ? "Unpin" : "Pin"} thread">${icon("pin", 11)}</button>
        <button type="button" class="thread-del-btn" data-del-sid="${escapeHtml(s.session_id)}" title="Delete thread">${icon("close", 11)}</button>
      </div>`
    )
    .join("");

  el.querySelectorAll(".thread-row").forEach((row) => {
    const sid = row.getAttribute("data-sid");
    row.addEventListener("click", (e) => {
      if (e.target.closest("[data-del-sid]") || e.target.closest("[data-pin-sid]")) return;
      openSession(sid);
    });
    row.addEventListener("dblclick", async () => {
      const current = state.sessions.find((s) => s.session_id === sid)?.title || "";
      const next = prompt("Rename conversation:", current);
      if (next && next.trim()) {
        await fetchJson(`/api/sessions/${encodeURIComponent(sid)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title: next.trim() }),
        });
        loadSessions();
      }
    });
  });

  el.querySelectorAll("[data-pin-sid]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const sid = btn.getAttribute("data-pin-sid");
      const { ok, data } = await fetchJson(`/api/sessions/${encodeURIComponent(sid)}/pin`, { method: "POST" });
      if (ok && data.sessions) {
        state.sessions = data.sessions;
        renderThreads();
      }
    });
  });

  el.querySelectorAll("[data-del-sid]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const sid = btn.getAttribute("data-del-sid");
      const { ok, data } = await fetchJson(`/api/sessions/${encodeURIComponent(sid)}`, { method: "DELETE" });
      if (ok) {
        state.sessions = data.sessions || [];
        state.activeSessionId = data.active_session_id;
        if (sid === state.activeSessionId || !$("chat-container").children.length) {
          $("chat-container").innerHTML = "";
          updateEmptyState();
        }
        renderThreads();
      }
    });
  });
}

async function startNewChat() {
  const { ok, data } = await fetchJson("/api/sessions/new", { method: "POST" });
  if (!ok) return;
  state.sessions = data.sessions || [];
  state.activeSessionId = data.session_id;
  $("chat-container").innerHTML = "";
  updateEmptyState();
  renderThreads();
  showToast("Started new conversation", "ok");
  $("composer-input")?.focus();
}

async function openSession(sessionId) {
  const { ok, data } = await fetchJson(`/api/sessions/${encodeURIComponent(sessionId)}`);
  if (!ok) return showToast(data.error || "Could not load thread", "error");
  state.activeSessionId = sessionId;
  state.lastUserPrompt = "";
  const feed = $("chat-container");
  feed.innerHTML = "";
  (data.messages || []).forEach((m) => {
    if (m.role === "user") {
      state.lastUserPrompt = m.content;
      appendUserMessage(m.content);
    } else {
      appendAssistantMessage(m.content, { fromHistory: true });
    }
  });
  updateEmptyState();
  renderThreads();
  scrollChatBottom(true);
}

function exportActiveSession() {
  const sid = state.activeSessionId;
  if (!sid) return showToast("No active session to export", "error");
  window.open(`/api/sessions/${encodeURIComponent(sid)}/export`, "_blank");
}

/* ============================================================================
   Mode Rail, Top Bar & Context Bars
   ============================================================================ */
function renderModeRail() {
  const container = $("mode-rail-groups");
  if (!container) return;
  const byId = new Map(state.modes.map((m) => [m.id, m]));
  container.innerHTML = MODE_GROUPS.map((group) => {
    const items = group.ids
      .map((id) => byId.get(id))
      .filter(Boolean)
      .map((m) => {
        const isActive = state.activeMode && state.activeMode.id === m.id;
        const shownModel = m.effective_model || m.primary_model;
        const isCustom = Boolean(m.model_override && m.model_override !== m.primary_model);
        return `
          <button type="button" class="mode-btn ${modeAccentClass(m)} ${isActive ? "active" : ""}" data-mode-id="${m.id}" title="${escapeHtml(m.description)} (Alt+${m.id})">
            <span class="mode-idx">M${m.id}</span>
            <span class="mode-meta">
              <span class="mode-name">${escapeHtml(m.short_name)}</span>
              <span class="mode-model">${escapeHtml(shownModel)}${isCustom ? ` <span class="custom-dot" title="Custom model override">•</span>` : ""}</span>
            </span>
          </button>`;
      })
      .join("");
    return `<div><div class="mode-group-label">${escapeHtml(group.label)}</div><div class="mode-list">${items}</div></div>`;
  }).join("");
  container.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => selectMode(Number(btn.getAttribute("data-mode-id"))));
  });
}

function renderCapabilityStrip(mode) {
  const strip = $("cap-strip");
  if (!strip || !mode) return;
  const caps = [
    ["MIC", mode.allow_mic, "Microphone listening"],
    ["TTS", mode.allow_speaker, "Voice playback"],
    ["FS", mode.allow_files, "Read local files"],
    ["WRITE", mode.allow_file_write, "Edit workspace files"],
    ["WEB", mode.allow_internet, "Live academic research"],
    ["MM", mode.allow_multimodal, "Vision & audio lab"],
  ];
  strip.innerHTML = caps
    .map(([l, on, tip]) => `<span class="cap-badge ${on ? "on" : ""}" title="${tip}: ${on ? "Enabled" : "Locked"}"><span class="cap-dot"></span>${l}</span>`)
    .join("");
}

function renderContextBars(mode) {
  ["ctx-scholar", "ctx-builder"].forEach((id) => $(id)?.classList.add("hidden"));
  if (!mode) return;
  document.body.setAttribute("data-mode", String(mode.id));
  if (mode.id === 3) {
    $("ctx-scholar")?.classList.remove("hidden");
  } else if (mode.id === 4) {
    $("ctx-builder")?.classList.remove("hidden");
  }
}

function updateActiveModeUI(mode) {
  if (!mode) return;
  state.activeMode = mode;
  $("topbar-mode-title").textContent = mode.name;
  renderModeRail();
  renderCapabilityStrip(mode);
  renderContextBars(mode);
  updateEmptyState();
  const speakToggle = $("speak-toggle");
  if (speakToggle) {
    const canSpeak = Boolean(mode.allow_speaker);
    speakToggle.disabled = !canSpeak;
    if (!canSpeak) speakToggle.checked = false;
    else {
      try { speakToggle.checked = localStorage.getItem("kaku_speak_reply") === "1"; } catch {}
    }
  }
  updateEnginePill();
}

function updateEnginePill(overrideState = null, overrideModel = null) {
  const pill = $("engine-pill");
  const dot = $("engine-dot");
  const txt = $("engine-text");
  if (!pill || !dot || !txt) return;
  const tState = overrideState || state.status?.transition_state?.state || "ready";
  const model =
    overrideModel ||
    state.activeMode?.effective_model ||
    state.status?.active_model ||
    state.activeMode?.primary_model ||
    "initializing";
  pill.classList.remove("swapping");
  dot.classList.remove("ok", "warn", "err");
  if (["loading", "switching", "unloading"].includes(tState)) {
    pill.classList.add("swapping");
    dot.classList.add("warn");
    txt.textContent = `Swapping · ${model}`;
  } else if (tState === "error" || (state.status && !state.status.llm_reachable)) {
    dot.classList.add("err");
    txt.textContent = `Offline · ${model}`;
  } else {
    dot.classList.add("ok");
    txt.textContent = model;
  }
}

async function fetchJson(url, opts = {}) {
  const resp = await fetch(url, opts);
  const data = await resp.json().catch(() => ({}));
  return { ok: resp.ok, status: resp.status, data };
}

async function loadModes() {
  const { ok, data } = await fetchJson("/api/modes");
  if (ok && Array.isArray(data.modes)) {
    state.modes = data.modes;
    updateActiveModeUI(data.active_mode || data.modes[0]);
  }
}

async function loadModels() {
  const { ok, data } = await fetchJson("/api/models");
  if (ok) {
    state.chatModels = data.chat_models || [];
    state.backgroundModels = data.background_models || [];
  }
}

function closeModelPopover() {
  state.modelPopoverOpen = false;
  $("model-popover")?.classList.add("hidden");
  $("engine-pill")?.setAttribute("aria-expanded", "false");
  $("engine-pill")?.classList.remove("open");
}

async function openModelPopover(modeId = null) {
  state.modelPopoverModeId = modeId || state.activeMode?.id || 1;
  state.modelPopoverOpen = true;
  $("engine-pill")?.setAttribute("aria-expanded", "true");
  $("engine-pill")?.classList.add("open");
  $("model-popover")?.classList.remove("hidden");
  renderModelPopover();
  if (!state.chatModels.length) {
    await loadModels();
    if (state.modelPopoverOpen) renderModelPopover();
  }
}

async function chooseModeModel(modeId, modelName) {
  const { ok, data } = await fetchJson("/api/modes/model", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: modeId, model: modelName }),
  });
  if (!ok) return showToast(data.error || "Could not switch model", "error");
  state.modes = data.modes || state.modes;
  if (data.active_mode) updateActiveModeUI(data.active_mode);
  else renderModeRail();
  renderModelPopover();
  const label = modelName ? `${data.effective_model}` : `default (${data.effective_model})`;
  showToast(`Mode ${modeId} set to ${label}`, "ok");
}

function renderModelPopover() {
  const pop = $("model-popover");
  if (!pop) return;
  const targetMode = state.modes.find((m) => m.id === state.modelPopoverModeId) || state.activeMode || state.modes[0];
  if (!targetMode) return;
  const effective = targetMode.effective_model || targetMode.primary_model;
  const isOverridden = Boolean(targetMode.model_override && targetMode.model_override !== targetMode.primary_model);

  const modeTabs = state.modes
    .map(
      (m) => `<button type="button" class="mp-mode-tab ${m.id === targetMode.id ? "active" : ""}" data-mp-mode="${m.id}">M${m.id} · ${escapeHtml(m.short_name)}</button>`
    )
    .join("");

  const cards = state.chatModels.length
    ? state.chatModels
        .map((mdl) => {
          const isSelected = mdl.name === effective;
          const isDefault = mdl.name === targetMode.primary_model;
          const tags = (mdl.tags || [])
            .map((t) => `<span class="mp-tag">${escapeHtml(t)}</span>`)
            .join("");
          return `
            <button type="button" class="mp-card ${isSelected ? "selected" : ""}" data-mp-model="${escapeHtml(mdl.name)}">
              <div class="mp-card-top">
                <div class="mp-card-title-row">
                  <span class="mp-label">${escapeHtml(mdl.label || mdl.name)}</span>
                  ${isSelected ? `<span class="mp-badge active">Active</span>` : ""}
                  ${isDefault ? `<span class="mp-badge">Default</span>` : ""}
                </div>
                <span class="mp-size mono">${escapeHtml(mdl.size_hint || "")}</span>
              </div>
              <div class="mp-code mono">${escapeHtml(mdl.name)}</div>
              <div class="mp-tags">${tags}</div>
              <p class="mp-desc"><strong>Abilities:</strong> ${escapeHtml(mdl.abilities || "")}</p>
              <p class="mp-desc"><strong>How it helps:</strong> ${escapeHtml(mdl.how_it_helps || "")}</p>
            </button>`;
        })
        .join("")
    : `<div class="ctx-note" style="padding:12px;">Loading installed Ollama models...</div>`;

  const bgHtml = state.backgroundModels
    .map(
      (bg) => `
      <div class="mp-bg-note">
        <div class="mp-card-top">
          <span class="mp-bg-title">${escapeHtml(bg.label || bg.name)} <span class="mono" style="opacity:.7">(${escapeHtml(bg.size_hint || "")})</span></span>
          <span class="mp-tag">Always-on BG</span>
        </div>
        <p class="mp-desc">${escapeHtml(bg.how_it_helps || bg.abilities || "")}</p>
      </div>`
    )
    .join("");

  pop.innerHTML = `
    <div class="mp-header">
      <div>
        <div class="mp-title">Choose Model · ${escapeHtml(targetMode.short_name)}</div>
        <div class="mp-sub">Pick any local model for Mode ${targetMode.id} (saved automatically)</div>
      </div>
      ${isOverridden ? `<button type="button" class="btn-ghost" id="mp-reset-btn" style="height:25px;padding:0 8px;">Reset default</button>` : ""}
      <button type="button" class="btn-icon" id="mp-close-btn" title="Close" style="width:25px;height:25px;">${icon("close", 12)}</button>
    </div>
    <div class="mp-mode-tabs">${modeTabs}</div>
    <div class="mp-list">${cards}</div>
    ${bgHtml}`;

  $("mp-close-btn")?.addEventListener("click", closeModelPopover);
  $("mp-reset-btn")?.addEventListener("click", () => chooseModeModel(targetMode.id, ""));
  pop.querySelectorAll("[data-mp-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.modelPopoverModeId = Number(btn.getAttribute("data-mp-mode"));
      renderModelPopover();
    });
  });
  pop.querySelectorAll("[data-mp-model]").forEach((btn) => {
    btn.addEventListener("click", () => chooseModeModel(targetMode.id, btn.getAttribute("data-mp-model")));
  });
}

async function selectMode(modeId) {
  const { ok, data } = await fetchJson("/api/modes/select", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: modeId }),
  });
  if (!ok) return showToast(data.error || "Mode switch failed", "error");
  state.modes = data.modes || state.modes;
  updateActiveModeUI(data.active_mode);
  showToast(`Switched to ${data.active_mode.short_name}`, "ok");
  if (state.inspectorOpen) refreshInspectorTab();
  $("composer-input")?.focus();
}

async function refreshStatus() {
  let res;
  try { res = await fetchJson("/api/status"); } catch { res = { ok: false, data: {} }; }
  const dot = $("rail-node-dot");
  const txt = $("rail-node-text");
  if (!res.ok) {
    if (dot && txt) {
      dot.classList.remove("ok", "warn");
      dot.classList.add("err");
      txt.textContent = "Server offline";
    }
    return;
  }
  const data = res.data;
  state.status = data;
  if (data.active_mode && (!state.activeMode || state.activeMode.id !== data.active_mode.id)) {
    updateActiveModeUI(data.active_mode);
  }
  updateEnginePill();
  if (dot && txt) {
    dot.classList.remove("ok", "warn", "err");
    if (data.agent_ready) {
      dot.classList.add("ok");
      txt.textContent = `Core Ready · ${formatUptime(data.uptime_seconds)}`;
    } else {
      dot.classList.add("warn");
      txt.textContent = "Booting Core...";
    }
  }
}

function updateVitalsChip(score) {
  const chip = $("vitals-chip-btn");
  if (!chip || typeof score !== "number") return;
  chip.textContent = `${score}%`;
  const color = score >= 80 ? "var(--emerald)" : score >= 50 ? "var(--amber)" : "var(--danger)";
  const bg = score >= 80 ? "rgba(34,197,94,0.08)" : score >= 50 ? "rgba(245,158,11,0.10)" : "rgba(239,68,68,0.12)";
  const brd = score >= 80 ? "rgba(34,197,94,0.32)" : score >= 50 ? "rgba(245,158,11,0.35)" : "rgba(239,68,68,0.38)";
  chip.style.color = color;
  chip.style.background = bg;
  chip.style.borderColor = brd;
}

async function refreshVitalsChip() {
  const vRes = await fetchJson("/api/vitals").catch(() => ({ ok: false }));
  if (vRes.ok && vRes.data) updateVitalsChip(vRes.data.score);
}

async function refreshTelemetry() {
  const { ok, data } = await fetchJson("/api/telemetry");
  if (!ok) return;
  const cpu = Math.round(data.cpu_percent || 0);
  const ram = Math.round(data.ram_percent || 0);
  $("tel-cpu").textContent = `${cpu}%`;
  $("tel-ram").textContent = `${ram}%`;
  $("tel-lat").textContent = data.avg_response_ms ? `${Math.round(data.avg_response_ms)}ms` : "—";
  const cpuBar = $("tel-cpu-bar");
  const ramBar = $("tel-ram-bar");
  if (cpuBar) cpuBar.style.width = `${Math.min(100, cpu)}%`;
  if (ramBar) ramBar.style.width = `${Math.min(100, ram)}%`;
}

function setSpeaking(flag) {
  state.speaking = flag;
  $("stop-btn")?.classList.toggle("live", flag || state.busy);
  $("topbar-stop-btn")?.classList.toggle("live", flag || state.busy);
  const sendBtn = $("send-btn");
  if (sendBtn) sendBtn.disabled = state.busy;
}

async function triggerStop() {
  if (state.abortCtrl) {
    state.abortCtrl.abort();
    state.abortCtrl = null;
  }
  state.busy = false;
  setSpeaking(false);
  const { ok } = await fetchJson("/api/audio/stop", { method: "POST" });
  if (ok) showToast("Stopped · Listening", "ok");
}

/* ============================================================================
   True Token-by-Token SSE Streaming Send Flow
   ============================================================================ */
async function sendMessage(rawText = null) {
  if (state.busy) return;
  const input = $("composer-input");
  const text = (rawText !== null ? rawText : input.value).trim();
  if (!text && !state.docAttachment && !state.mediaPayload) return;

  // Execute inline /slash command if present
  if (rawText === null && text.startsWith("/")) {
    const [cmdTok, ...rest] = text.split(/\s+/);
    const hit = SLASH_COMMANDS.find((c) => c.cmd === cmdTok.toLowerCase());
    if (hit) {
      input.value = "";
      autoResizeComposer();
      hideSlashMenu();
      await hit.run(rest.join(" ").trim());
      return;
    }
  }

  hideSlashMenu();
  if (rawText === null) {
    input.value = "";
    autoResizeComposer();
  }

  if (state.activeMode?.id === 3 && state.mediaPayload) {
    await runMultimodalAnalyze(text || "Analyze this media thoroughly.");
    return;
  }

  const doc = state.docAttachment;
  const displayPrompt = doc ? `[Attached: ${doc.name}]\n${text || "Analyze this document."}` : text;
  const effectiveMsg = text || "Analyze the attached document carefully.";
  state.lastUserPrompt = effectiveMsg;
  appendUserMessage(displayPrompt);
  clearDocAttachment();

  const assistantEl = createStreamingAssistantMessage();
  const mdSlot = assistantEl.querySelector(".stream-body");
  const srcSlot = assistantEl.querySelector(".stream-sources");
  const thinkSlot = assistantEl.querySelector(".stream-thinking");

  state.busy = true;
  setSpeaking(true);
  const ctrl = new AbortController();
  state.abortCtrl = ctrl;

  let accum = "";
  let thinking = "";
  let sources = [];
  let finalized = false;

  try {
    const speak = Boolean($("speak-toggle")?.checked && state.activeMode?.allow_speaker);
    const resp = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: ctrl.signal,
      body: JSON.stringify({
        message: effectiveMsg,
        speak,
        response_style: state.responseStyle || "balanced",
        attachment_name: doc?.name || "",
        attachment_text: doc?.text || "",
      }),
    });

    if (!resp.ok || !resp.body) {
      const errData = await resp.json().catch(() => ({}));
      finalizeAssistantElement(assistantEl, errData.error || "Request failed.");
      return;
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";

      for (const blk of blocks) {
        if (!blk.trim()) continue;
        let evName = "message";
        let dataLine = "";
        for (const line of blk.split("\n")) {
          if (line.startsWith("event:")) evName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLine += line.slice(5).trim();
        }
        if (!dataLine) continue;
        let payload;
        try { payload = JSON.parse(dataLine); } catch { continue; }

        if (evName === "sources") {
          sources = payload.sources || [];
          if (srcSlot) srcSlot.innerHTML = buildSourcesHtml(sources);
        } else if (evName === "thinking") {
          thinking = payload.text || "";
          if (thinkSlot) thinkSlot.innerHTML = buildThinkingHtml(thinking);
        } else if (evName === "replace") {
          accum = payload.text || "";
          if (mdSlot) mdSlot.innerHTML = renderMarkdown(accum) + `<span class="stream-caret"></span>`;
        } else if (evName === "token") {
          accum += payload.text || "";
          if (mdSlot) {
            mdSlot.innerHTML = renderMarkdown(accum) + `<span class="stream-caret"></span>`;
            scrollChatBottom();
          }
        } else if (evName === "done") {
          finalized = true;
          if (payload.session_id) state.activeSessionId = payload.session_id;
          finalizeAssistantElement(assistantEl, payload.text || accum, {
            model: payload.model,
            latency_ms: payload.latency_ms,
            options: payload.options,
            sources: payload.sources || sources,
            thinking: payload.thinking || thinking,
          });
        } else if (evName === "error") {
          finalized = true;
          finalizeAssistantElement(assistantEl, payload.error || "Stream error.");
        }
      }
    }

    if (!finalized) {
      finalizeAssistantElement(assistantEl, accum || "Stopped.", { sources, thinking });
    }
    loadSessions();
  } catch (err) {
    if (err.name === "AbortError") {
      finalizeAssistantElement(assistantEl, accum || "Generation stopped.", { sources, thinking });
    } else {
      finalizeAssistantElement(assistantEl, `Connection error: ${err.message}`);
    }
  } finally {
    state.abortCtrl = null;
    state.busy = false;
    setSpeaking(false);
    refreshTelemetry();
  }
}

/* ============================================================================
   Attachments (Universal Text/Code + Mode 4 Multimodal Media)
   ============================================================================ */
function renderComposerAttachments() {
  const bar = $("composer-attachments");
  if (!bar) return;
  if (!state.docAttachment) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  bar.innerHTML = `<span class="attach-chip">${icon("file", 12)}<span>${escapeHtml(state.docAttachment.name)}</span><button type="button" id="clear-doc-btn" title="Remove">${icon("close", 11)}</button></span>`;
  $("clear-doc-btn")?.addEventListener("click", clearDocAttachment);
}

function clearDocAttachment() {
  state.docAttachment = null;
  renderComposerAttachments();
}

function attachComposerFile(file) {
  if (!file) return;
  const isMedia = file.type.startsWith("image/") || file.type.startsWith("audio/") || /\.(png|jpe?g|webp|gif|wav|mp3|m4a|ogg|flac)$/i.test(file.name);
  if (isMedia) {
    if (state.activeMode?.id !== 3) {
      showToast("Switch to Mode 3 (Scholar) to attach images or audio", "error");
      return;
    }
    stageMediaFile(file);
    return;
  }
  if (file.size > 512 * 1024) {
    showToast("Document exceeds 512 KB limit", "error");
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    state.docAttachment = {
      name: file.name,
      text: String(reader.result || "").slice(0, 24000),
    };
    renderComposerAttachments();
    showToast(`Attached ${file.name}`, "ok");
  };
  reader.readAsText(file);
}

async function runMultimodalAnalyze(prompt) {
  const payload = state.mediaPayload;
  if (!payload) return showToast("Attach an image or audio file first", "error");
  appendUserMessage(`[${payload.media_type.toUpperCase()}: ${payload.filename}] ${prompt}`);
  const el = createStreamingAssistantMessage();
  state.busy = true;
  setSpeaking(true);
  try {
    const { ok, data } = await fetchJson("/api/multimodal/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        media_b64: payload.media_b64,
        media_type: payload.media_type,
        filename: payload.filename,
        prompt,
        speak: Boolean($("speak-toggle")?.checked && state.activeMode?.allow_speaker),
      }),
    });
    finalizeAssistantElement(el, ok ? data.reply : data.error || "Multimodal analysis failed", {
      model: data.model,
      latency_ms: data.latency_ms,
      thinking: data.thinking,
    });
    if (ok) clearStagedMedia();
  } finally {
    state.busy = false;
    setSpeaking(false);
  }
}

function stageMediaFile(file) {
  if (!file) return;
  const isAudio = file.type.startsWith("audio/") || /\.(wav|mp3|m4a|ogg|flac|webm)$/i.test(file.name);
  const reader = new FileReader();
  reader.onload = () => {
    const dataUrl = String(reader.result || "");
    state.mediaPayload = { media_b64: dataUrl, media_type: isAudio ? "audio" : "image", filename: file.name };
    const preview = $("media-staged-chip");
    if (preview) {
      preview.classList.remove("hidden");
      preview.innerHTML = isAudio
        ? `${icon("spark", 12)}<span>${escapeHtml(file.name)}</span><button type="button" id="clear-media-btn">${icon("close", 12)}</button>`
        : `<img src="${dataUrl}" alt="" /><span>${escapeHtml(file.name)}</span><button type="button" id="clear-media-btn">${icon("close", 12)}</button>`;
      $("clear-media-btn")?.addEventListener("click", (e) => {
        e.stopPropagation();
        clearStagedMedia();
      });
    }
    showToast(`Attached ${file.name}`, "ok");
  };
  reader.readAsDataURL(file);
}

function clearStagedMedia() {
  state.mediaPayload = null;
  const preview = $("media-staged-chip");
  if (preview) {
    preview.classList.add("hidden");
    preview.innerHTML = "";
  }
}

/* ============================================================================
   Live Canvas Artifacts + Inspector Drawer
   ============================================================================ */
function openInCanvas(code, lang = "html") {
  state.canvas = {
    lang,
    code,
    view: ["html", "htm", "svg"].includes(lang) ? "preview" : "source",
  };
  $("inspector").classList.add("wide");
  toggleInspector(true);
  switchInspectorTab("canvas");
}

function toggleInspector(force = null) {
  state.inspectorOpen = force === null ? !state.inspectorOpen : force;
  $("inspector").classList.toggle("collapsed", !state.inspectorOpen);
  $("inspector-toggle-btn").classList.toggle("active", state.inspectorOpen);
  if (!state.inspectorOpen) $("inspector").classList.remove("wide");
  try { localStorage.setItem("kaku_inspector_open", state.inspectorOpen ? "1" : "0"); } catch {}
  if (state.inspectorOpen) refreshInspectorTab();
}

function switchInspectorTab(tab) {
  state.inspectorTab = tab;
  $("inspector").classList.toggle("wide", tab === "canvas" && Boolean(state.canvas.code));
  try { localStorage.setItem("kaku_inspector_tab", tab); } catch {}
  document.querySelectorAll(".insp-tab").forEach((el) => el.classList.toggle("active", el.getAttribute("data-tab") === tab));
  refreshInspectorTab();
}

async function refreshInspectorTab() {
  const body = $("inspector-body");
  if (!body) return;
  const tab = state.inspectorTab;

  if (tab === "canvas") {
    const canPreview = ["html", "htm", "svg"].includes(state.canvas.lang);
    const hasCode = Boolean(state.canvas.code);
    body.innerHTML = `
      <div class="insp-card">
        <div class="canvas-toolbar">
          <span class="ctx-tag cyan">${escapeHtml(state.canvas.lang || "artifact")}</span>
          <div class="code-header-actions">
            ${canPreview ? `<button type="button" class="btn-ghost" id="cv-toggle-view" style="height:25px;padding:0 8px;">${icon("eye", 12)}<span>${state.canvas.view === "preview" ? "Source" : "Preview"}</span></button>` : ""}
            <button type="button" class="btn-ghost" id="cv-copy" style="height:25px;padding:0 8px;">${icon("copy", 12)}<span>Copy</span></button>
            <button type="button" class="btn-ghost" id="cv-download" style="height:25px;padding:0 8px;">${icon("download", 12)}<span>Save</span></button>
            ${hasCode ? `<button type="button" class="btn-ghost" id="cv-clear" style="height:25px;padding:0 8px;" title="Clear canvas">${icon("trash", 12)}</button>` : ""}
          </div>
        </div>
        ${
          !hasCode
            ? `<p class="ctx-note" style="margin:10px 0;">Click <strong>Canvas</strong> on any code block in chat to edit, download, or live-preview HTML/SVG artifacts here.</p>`
            : state.canvas.view === "preview" && canPreview
            ? `<iframe class="canvas-preview-frame" id="cv-iframe" sandbox="allow-scripts" title="Artifact live preview"></iframe>`
            : `<textarea class="insp-textarea canvas-editor" id="cv-editor">${escapeHtml(state.canvas.code)}</textarea>`
        }
      </div>`;
    const iframe = $("cv-iframe");
    if (iframe) iframe.srcdoc = state.canvas.code;
    $("cv-editor")?.addEventListener("input", (e) => { state.canvas.code = e.target.value; });
    $("cv-toggle-view")?.addEventListener("click", () => {
      state.canvas.view = state.canvas.view === "preview" ? "source" : "preview";
      refreshInspectorTab();
    });
    $("cv-copy")?.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(state.canvas.code || "");
        showToast("Copied Canvas content", "ok");
      } catch {
        showToast("Clipboard unavailable", "error");
      }
    });
    $("cv-download")?.addEventListener("click", () => {
      const ext = LANG_EXT[state.canvas.lang] || "txt";
      const blob = new Blob([state.canvas.code || ""], { type: "text/plain" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `kaku-artifact.${ext}`;
      a.click();
      URL.revokeObjectURL(url);
    });
    $("cv-clear")?.addEventListener("click", () => {
      state.canvas.code = "";
      state.canvas.view = "source";
      $("inspector").classList.remove("wide");
      refreshInspectorTab();
    });
    return;
  }

  if (tab === "vitals") {
    body.innerHTML = `<div class="insp-card"><span class="ctx-note">Scanning internal organs...</span></div>`;
    const { ok, data } = await fetchJson("/api/vitals");
    if (!ok) {
      body.innerHTML = `<div class="insp-card"><span class="ctx-note">Vitals unavailable.</span></div>`;
      return;
    }
    updateVitalsChip(data.score);
    const o = data.organs || {};
    const gpuStr = o.gpu?.available ? `${o.gpu.used_mb}/${o.gpu.total_mb} MB (${o.gpu.used_pct}%)` : "CPU fallback";
    const tone = data.score >= 80 ? "var(--emerald)" : data.score >= 50 ? "var(--amber)" : "var(--danger)";
    body.innerHTML = `
      <div class="insp-card">
        <div class="insp-row"><span class="insp-field-label">Health Score</span><span class="mono" style="font-size:16px;font-weight:700;color:${tone};">${data.score}% · ${escapeHtml(data.status)}</span></div>
        ${(data.issues || []).length ? `<div class="ctx-note" style="color:var(--amber);">${data.issues.map((x) => `• ${escapeHtml(x)}`).join("<br/>")}</div>` : `<span class="ctx-note">All internal organs nominal.</span>`}
      </div>
      <div class="insp-card">
        <div class="insp-row"><span class="insp-field-label">Brain (LLM)</span><span class="mono" style="font-size:10.5px;">${o.brain?.ok ? "OK" : "DOWN"} · ${escapeHtml(o.brain?.circuit_breaker || "closed")}</span></div>
        <div class="insp-row"><span class="insp-field-label">GPU VRAM</span><span class="mono" style="font-size:10.5px;">${escapeHtml(gpuStr)}</span></div>
        <div class="insp-row"><span class="insp-field-label">Ears / STT</span><span class="mono" style="font-size:10.5px;">${escapeHtml(o.ears?.stt_device || "standby")} · ${o.ears?.audio_nodes ?? 0} node</span></div>
        <div class="insp-row"><span class="insp-field-label">Watchdog</span><span class="mono" style="font-size:10.5px;">${o.ears?.watchdog_recoveries ?? 0} recoveries</span></div>
        <div class="insp-row"><span class="insp-field-label">Voice (TTS)</span><span class="mono" style="font-size:10.5px;">${o.voice?.ok ? "READY" : "MISSING"} · WASAPI</span></div>
        <div class="insp-row"><span class="insp-field-label">Memory (DB)</span><span class="mono" style="font-size:10.5px;">${escapeHtml(o.memory?.integrity || "?")} · ${escapeHtml(o.memory?.journal_mode || "")}</span></div>
        <div class="insp-row"><span class="insp-field-label">Free RAM</span><span class="mono" style="font-size:10.5px;">${o.resources?.ram_free_gb ?? "—"} GB</span></div>
        <div class="insp-row"><span class="insp-field-label">Disk Free</span><span class="mono" style="font-size:10.5px;">${o.resources?.disk_free_gb ?? 0} GB</span></div>
      </div>
      <button type="button" class="btn-primary-sm" id="vitals-heal-btn">Run Self-Heal &amp; Backup</button>
      <div id="vitals-heal-log" class="ctx-note"></div>`;
    $("vitals-heal-btn")?.addEventListener("click", async () => {
      const btn = $("vitals-heal-btn");
      btn.disabled = true;
      btn.textContent = "Healing...";
      const { ok: hOk, data: hData } = await fetchJson("/api/vitals/heal", { method: "POST" });
      btn.disabled = false;
      btn.textContent = "Run Self-Heal & Backup";
      showToast(hOk ? "Self-heal complete" : "Self-heal warning", hOk ? "ok" : "error");
      const logEl = $("vitals-heal-log");
      if (logEl) logEl.innerHTML = (hData.actions || []).map((a) => `✓ ${escapeHtml(a)}`).join("<br/>");
      refreshTelemetry();
      refreshVitalsChip();
    });
    return;
  }

  if (tab === "apps") {
    body.innerHTML = `<div class="insp-card"><span class="insp-field-label">Running Windows</span><span class="ctx-note">Querying workstation...</span></div>`;
    const { ok, data } = await fetchJson("/api/tools/apps");
    if (!ok) {
      body.innerHTML = `<div class="insp-card"><span class="insp-field-label">Locked</span><span class="ctx-note">${escapeHtml(data.error || "Switch to Mode 2+ to inspect apps.")}</span></div>`;
      return;
    }
    const list = (data.running || []).slice(0, 20);
    body.innerHTML = `
      <div class="insp-card"><div class="insp-row"><span class="insp-field-label">Indexed Applications</span><span class="mono">${data.indexed_count || 0}</span></div></div>
      <div class="insp-list">${list.length ? list.map((a) => `<div class="insp-item"><span class="insp-item-name">${icon("cpu", 13)}<span>${escapeHtml(a.name)}</span></span></div>`).join("") : `<span class="ctx-note">No visible application windows.</span>`}</div>`;
    return;
  }

  if (tab === "files") {
    body.innerHTML = `<div class="insp-card"><span class="ctx-note">Loading workspace...</span></div>`;
    const queryPath = state.currentFilesDir ? `?path=${encodeURIComponent(state.currentFilesDir)}` : "";
    const { ok, data } = await fetchJson(`/api/studio/files${queryPath}`);
    if (!ok) {
      body.innerHTML = `<div class="insp-card"><span class="insp-field-label">Locked</span><span class="ctx-note">${escapeHtml(data.error || "Switch to Mode 2+ for file access.")}</span></div>`;
      return;
    }
    const entries = data.entries || [];
    const curDir = data.path || "";
    const canWrite = Boolean(state.activeMode?.allow_file_write);
    body.innerHTML = `
      <div class="insp-card">
        <div class="insp-row">
          <span class="insp-field-label">Files (${entries.length})</span>
          <div class="code-header-actions">
            ${data.parent ? `<button type="button" class="btn-ghost" id="insp-up-dir" style="height:24px;padding:0 7px;" title="Parent folder">↑ Up</button>` : ""}
            ${canWrite ? `<button type="button" class="btn-ghost" id="insp-new-file" style="height:24px;padding:0 7px;" title="Create new file">+ File</button>` : ""}
            <button type="button" class="btn-ghost" id="insp-refresh-files" style="height:24px;padding:0 7px;" title="Refresh">${icon("refresh", 12)}</button>
          </div>
        </div>
        <span class="mono" style="font-size:10px;color:var(--text-muted);word-break:break-all;">${escapeHtml(curDir)}</span>
      </div>
      <div class="insp-list">${entries.length ? entries.map((e) => `<button type="button" class="insp-item" data-file-path="${escapeHtml(e.path)}" data-is-dir="${e.is_dir}"><span class="insp-item-name">${icon(e.is_dir ? "folder" : "file", 13)}<span>${escapeHtml(e.name)}</span></span><span class="mono" style="font-size:10px;color:var(--text-muted);">${e.is_dir ? "DIR" : `${e.size_kb} KB`}</span></button>`).join("") : `<span class="ctx-note">Directory is empty.</span>`}</div>
      <div id="insp-file-preview"></div>`;

    $("insp-refresh-files")?.addEventListener("click", refreshInspectorTab);
    $("insp-up-dir")?.addEventListener("click", () => {
      state.currentFilesDir = data.parent || "";
      refreshInspectorTab();
    });
    $("insp-new-file")?.addEventListener("click", async () => {
      const fname = prompt("New file name (inside current folder):", "notes.md");
      if (!fname || !fname.trim()) return;
      const sep = curDir.includes("\\") ? "\\" : "/";
      const fullPath = `${curDir.replace(/[\\/]+$/, "")}${sep}${fname.trim()}`;
      const { ok: sOk, data: sData } = await fetchJson("/api/studio/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: fullPath, content: "", overwrite: false }),
      });
      if (!sOk) return showToast(sData.error || sData.message || "Could not create file", "error");
      showToast(`Created ${fname.trim()}`, "ok");
      refreshInspectorTab();
    });
    body.querySelectorAll("[data-file-path]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const p = btn.getAttribute("data-file-path");
        if (btn.getAttribute("data-is-dir") === "true") {
          state.currentFilesDir = p;
          refreshInspectorTab();
          return;
        }
        const { ok: rOk, data: rData } = await fetchJson(`/api/studio/read?path=${encodeURIComponent(p)}`);
        if (!rOk) return showToast(rData.error || "Cannot read file", "error");
        const baseName = p.split(/[\\/]/).pop() || "file.txt";
        const ext = (baseName.split(".").pop() || "text").toLowerCase();
        $("insp-file-preview").innerHTML = `
          <div class="insp-card">
            <div class="insp-row">
              <span class="insp-field-label">${escapeHtml(baseName)}</span>
              <button type="button" class="btn-ghost" id="insp-to-canvas" style="height:24px;padding:0 8px;">${icon("eye", 12)}<span>Canvas</span></button>
            </div>
            <textarea class="insp-textarea" id="insp-editor" ${canWrite ? "" : "readonly"}>${escapeHtml(rData.content || "")}</textarea>
            ${rData.truncated ? `<span class="ctx-note" style="color:var(--amber);">Preview truncated at 120,000 characters.</span>` : ""}
            ${canWrite ? `<div class="code-header-actions"><button type="button" class="btn-ghost" id="insp-diff-btn" style="flex:1;justify-content:center;">Diff Preview</button><button type="button" class="btn-primary-sm" id="insp-save-btn" style="flex:1;">Save Changes</button></div><div id="insp-diff-box"></div>` : `<span class="ctx-note">Read-only. Switch to Mode 4 (Builder) to edit.</span>`}
          </div>`;
        $("insp-to-canvas")?.addEventListener("click", () => {
          openInCanvas($("insp-editor")?.value || rData.content || "", ext);
        });
        $("insp-diff-btn")?.addEventListener("click", async () => {
          const box = $("insp-diff-box");
          if (!box) return;
          box.innerHTML = `<span class="ctx-note">Computing diff...</span>`;
          const { ok: dOk, data: dData } = await fetchJson("/api/studio/diff", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: p, content: $("insp-editor").value }),
          });
          if (!dOk) {
            box.innerHTML = `<span class="ctx-note" style="color:var(--danger);">${escapeHtml(dData.error || "Diff unavailable")}</span>`;
            return;
          }
          if (!dData.has_changes) {
            box.innerHTML = `<span class="ctx-note">No changes vs disk (git: ${escapeHtml(dData.git_state || "n/a")}).</span>`;
            return;
          }
          const linesHtml = String(dData.diff || "")
            .split("\n")
            .map((ln) => {
              const cls = ln.startsWith("+++") || ln.startsWith("---")
                ? "diff-meta"
                : ln.startsWith("@@")
                ? "diff-hunk"
                : ln.startsWith("+")
                ? "diff-add"
                : ln.startsWith("-")
                ? "diff-del"
                : "";
              return `<div class="${cls}">${escapeHtml(ln || " ")}</div>`;
            })
            .join("");
          box.innerHTML = `
            <div class="diff-viewer">
              <div class="diff-summary mono">+${dData.added} / -${dData.removed} · git: ${escapeHtml(dData.git_state || "n/a")}</div>
              <div class="diff-lines mono">${linesHtml}</div>
            </div>`;
        });
        $("insp-save-btn")?.addEventListener("click", async () => {
          const { ok: sOk, data: sData } = await fetchJson("/api/studio/save", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: p, content: $("insp-editor").value, overwrite: true }),
          });
          showToast(sOk ? "File saved" : sData.error || "Save failed", sOk ? "ok" : "error");
          if (sOk && $("insp-diff-box")) $("insp-diff-box").innerHTML = "";
        });
      });
    });
    return;
  }

  if (tab === "scaffold") {
    const canWrite = Boolean(state.activeMode?.allow_file_write);
    body.innerHTML = `
      <div class="insp-card">
        <span class="insp-field-label">Scaffold Project</span>
        <input type="text" class="insp-input" id="scaf-name" placeholder="e.g. vision_classifier" />
        <select class="insp-select" id="scaf-tpl">
          <option value="ml_pipeline">ML Pipeline</option>
          <option value="pytorch_dl">PyTorch Deep Learning</option>
          <option value="fastapi_ai">FastAPI AI Service</option>
          <option value="dsa_practice">DSA Practice</option>
          <option value="python">Python Package</option>
        </select>
        <button type="button" class="btn-primary-sm" id="scaf-go" ${canWrite ? "" : "disabled"}>Create Template</button>
        ${canWrite ? "" : `<span class="ctx-note">Switch to Mode 4 (Builder) to scaffold projects.</span>`}
      </div>`;
    $("scaf-go")?.addEventListener("click", async () => {
      const name = $("scaf-name").value.trim();
      if (!name) return showToast("Enter a project name", "error");
      const { ok, data } = await fetchJson("/api/studio/scaffold", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, template: $("scaf-tpl").value }),
      });
      showToast(ok ? "Project scaffolded" : data.error || "Scaffold failed", ok ? "ok" : "error");
      if (ok) appendSystemEvent(data.message || `Created ${name}`);
    });
    return;
  }

  const mem = state.status?.memory_stats || {};
  const factsRes = await fetchJson("/api/memory/facts").catch(() => ({ ok: false, data: { facts: [] } }));
  const facts = (factsRes.ok && factsRes.data?.facts) || [];
  body.innerHTML = `
    <div class="insp-card">
      <div class="insp-row"><span class="insp-field-label">Embed Model</span><span class="mono" style="font-size:10.5px;">${escapeHtml(state.status?.embedding_model || "nomic-embed-text:v1.5")}</span></div>
      <div class="insp-row"><span class="insp-field-label">Stored Vectors</span><span class="mono">${mem.semantic_vectors ?? 0}</span></div>
      <div class="insp-row"><span class="insp-field-label">Messages</span><span class="mono">${mem.total_messages ?? 0}</span></div>
      <div class="insp-row"><span class="insp-field-label">Sessions</span><span class="mono">${mem.total_sessions ?? 0}</span></div>
    </div>
    <div class="insp-card">
      <span class="insp-field-label">Saved Memories (${facts.length})</span>
      <div class="insp-list" id="mem-facts-list">
        ${
          facts.length
            ? facts
                .map(
                  (f) => `<div class="insp-item"><span class="insp-item-name" style="flex-direction:column;align-items:flex-start;gap:1px;"><span class="mono" style="font-size:9.5px;color:var(--accent);">${escapeHtml(f.key)}</span><span style="font-size:11.5px;white-space:normal;">${escapeHtml(f.value)}</span></span><button type="button" class="thread-del-btn" style="opacity:0.85;" data-del-fact="${escapeHtml(f.key)}" title="Forget">${icon("close", 11)}</button></div>`
                )
                .join("")
            : `<span class="ctx-note">No saved facts yet. Say "remember that ..." in chat or add one below.</span>`
        }
      </div>
      <input type="text" class="insp-input" id="fact-key" placeholder="Label (e.g. goal, major)" />
      <input type="text" class="insp-input" id="fact-val" placeholder="What KAKU should remember..." />
      <button type="button" class="btn-primary-sm" id="fact-add-btn">Save Memory</button>
    </div>
    <div class="insp-card">
      <span class="insp-field-label">Index Local Notes</span>
      <input type="text" class="insp-input" id="rag-path" placeholder="Optional path (defaults to projects)" />
      <button type="button" class="btn-primary-sm" id="rag-index-btn">Run Semantic Indexing</button>
    </div>`;
  $("fact-add-btn")?.addEventListener("click", async () => {
    const key = $("fact-key").value.trim();
    const value = $("fact-val").value.trim();
    if (!key || !value) return showToast("Enter both label and memory text", "error");
    const { ok, data } = await fetchJson("/api/memory/facts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key, value }),
    });
    showToast(ok ? "Memory saved" : data.error || "Could not save memory", ok ? "ok" : "error");
    if (ok) refreshInspectorTab();
  });
  body.querySelectorAll("[data-del-fact]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const k = btn.getAttribute("data-del-fact");
      const { ok } = await fetchJson(`/api/memory/facts/${encodeURIComponent(k)}`, { method: "DELETE" });
      if (ok) {
        showToast(`Forgot ${k}`, "ok");
        refreshInspectorTab();
      }
    });
  });
  $("rag-index-btn")?.addEventListener("click", async () => {
    const { ok, data } = await fetchJson("/api/memory/index", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: $("rag-path").value.trim() }),
    });
    showToast(ok ? `Indexed ${data.indexed_chunks} chunks` : data.error || "Indexing failed", ok ? "ok" : "error");
    refreshStatus();
  });
}

async function clearChat() {
  await fetchJson("/api/chat/clear", { method: "POST" });
  $("chat-container").innerHTML = "";
  updateEmptyState();
  loadSessions();
  showToast("Session cleared", "ok");
}

function autoResizeComposer() {
  const el = $("composer-input");
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 150)}px`;
}

/* ============================================================================
   Command Palette (Ctrl+K) — Modes, Actions & Saved Threads
   ============================================================================ */
function openPalette() {
  $("palette-backdrop").classList.remove("hidden");
  const input = $("palette-search");
  input.value = "";
  renderPaletteItems("");
  input.focus();
}

function closePalette() {
  $("palette-backdrop").classList.add("hidden");
}

function buildPaletteCatalog() {
  const actions = [
    { label: "Switch Model...", sub: "Pick engine & view abilities per mode", run: () => openModelPopover() },
    { label: "Shortcuts & Powers Guide", sub: "Hotkeys, slash commands & voice triggers (?)", run: () => $("guide-backdrop")?.classList.remove("hidden") },
    { label: "New Chat", sub: "Start fresh thread", run: () => startNewChat() },
    { label: "Open Vitals & Self-Heal", sub: "Internal organ health monitor", run: () => { toggleInspector(true); switchInspectorTab("vitals"); } },
    { label: "Open Canvas", sub: "Live artifact editor & HTML preview", run: () => { toggleInspector(true); switchInspectorTab("canvas"); } },
    { label: "Export Conversation", sub: "Download Markdown transcript", run: () => exportActiveSession() },
    { label: "Stop Speaking / Generating", sub: "Abort immediately", run: () => triggerStop() },
    { label: "Toggle Inspector", sub: "Canvas, Apps, Files, Scaffold & Memory", run: () => toggleInspector() },
  ];
  const modeActions = state.modes.map((m) => ({
    label: `Mode ${m.id}: ${m.short_name}`,
    sub: m.primary_model,
    run: () => selectMode(m.id),
  }));
  const threadActions = state.sessions.slice(0, 12).map((s) => ({
    label: `Thread: ${s.title}`,
    sub: `${s.turn_count} msgs`,
    run: () => openSession(s.session_id),
  }));
  return [...actions, ...modeActions, ...threadActions];
}

function renderPaletteItems(query) {
  const q = query.toLowerCase().trim();
  const catalog = buildPaletteCatalog().filter((it) => !q || it.label.toLowerCase().includes(q) || it.sub.toLowerCase().includes(q));
  state.paletteItems = catalog;
  state.paletteIndex = 0;
  const list = $("palette-list");
  list.innerHTML = catalog
    .map((it, i) => `<button type="button" class="palette-item ${i === 0 ? "selected" : ""}" data-pidx="${i}"><span>${escapeHtml(it.label)}</span><span class="mono" style="font-size:10px;color:var(--text-muted);">${escapeHtml(it.sub)}</span></button>`)
    .join("");
  list.querySelectorAll(".palette-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      closePalette();
      state.paletteItems[Number(btn.getAttribute("data-pidx"))]?.run();
    });
  });
}

/* ============================================================================
   WebSocket & Sparkline
   ============================================================================ */
let _wsRetryDelay = 2500;

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/events`);
  state.ws = ws;
  ws.onopen = () => {
    _wsRetryDelay = 2500;
    const dot = $("rail-node-dot");
    if (dot && state.status?.agent_ready) { dot.classList.remove("warn", "err"); dot.classList.add("ok"); }
  };
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.event === "ping") return ws.send(JSON.stringify({ event: "pong" }));
      if (msg.event === "speech_start") { state.lastSparkLevel = Math.min(1, Math.max(0.25, (msg.rms || 600) / 2200)); return; }
      if (msg.event === "speech_end") { state.lastSparkLevel = 0.08; return; }
      if (msg.event === "transcription" && msg.text) return appendUserMessage(msg.text);
      if (msg.event === "response" && msg.source === "voice") {
        appendAssistantMessage(msg.text || "", { model: msg.model, options: msg.options, sources: msg.sources, thinking: msg.thinking });
        setSpeaking(false);
        loadSessions();
        return;
      }
      if (msg.event === "speech_interrupted") { setSpeaking(false); appendSystemEvent("Speech interrupted · Listening"); return; }
      if (msg.event === "mode_changed" && msg.mode) return updateActiveModeUI(msg.mode);
      if (msg.event === "model_status") updateEnginePill(msg.state, msg.model);
    } catch {}
  };
  ws.onclose = () => {
    const dot = $("rail-node-dot");
    const txt = $("rail-node-text");
    if (dot) { dot.classList.remove("ok"); dot.classList.add("warn"); }
    if (txt) txt.textContent = "Reconnecting...";
    const wait = _wsRetryDelay;
    _wsRetryDelay = Math.min(10000, Math.round(_wsRetryDelay * 1.5));
    setTimeout(connectWebSocket, wait);
  };
}

function startSparklineLoop() {
  const canvas = $("audio-sparkline");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const samples = new Array(24).fill(0.08);
  const draw = () => {
    if (document.hidden) {
      setTimeout(draw, 400);
      return;
    }
    const level = state.speaking
      ? 0.35 + Math.random() * 0.55
      : state.lastSparkLevel > 0.1
      ? state.lastSparkLevel * (0.7 + Math.random() * 0.5)
      : 0.06 + Math.random() * 0.05;
    samples.shift();
    samples.push(level);
    state.lastSparkLevel = Math.max(0.08, state.lastSparkLevel * 0.92);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const mid = canvas.height / 2;
    samples.forEach((v, i) => {
      const h = Math.max(2, v * (canvas.height - 4));
      ctx.fillStyle = state.speaking ? "#ef4444" : v > 0.2 ? "#38bdf8" : "rgba(148,163,184,0.35)";
      ctx.fillRect(i * 3 + 1, mid - h / 2, 2, h);
    });
    setTimeout(draw, state.speaking ? 110 : 160);
  };
  draw();
}

function hydrateStaticIcons() {
  document.querySelectorAll("[data-icon]").forEach((el) => {
    el.innerHTML = icon(el.getAttribute("data-icon"), Number(el.getAttribute("data-icon-size") || 15));
  });
}

function hideSlashMenu() {
  const menu = $("slash-menu");
  if (!menu) return;
  menu.classList.add("hidden");
  state.slashMatches = [];
  state.slashIndex = 0;
}

function updateSlashMenu(val) {
  const menu = $("slash-menu");
  if (!menu) return;
  if (!val.startsWith("/") || val.includes(" ")) {
    hideSlashMenu();
    return;
  }
  const q = val.toLowerCase();
  const matches = SLASH_COMMANDS.filter((c) => c.cmd.startsWith(q));
  if (!matches.length) {
    hideSlashMenu();
    return;
  }
  state.slashMatches = matches;
  if (state.slashIndex >= matches.length) state.slashIndex = 0;
  menu.classList.remove("hidden");
  menu.innerHTML = matches
    .map(
      (c, i) => `
      <button type="button" class="slash-item ${i === state.slashIndex ? "selected" : ""}" data-slash-idx="${i}">
        <span class="slash-cmd">${escapeHtml(c.cmd)}</span>
        <span class="slash-desc">${escapeHtml(c.desc)}</span>
      </button>`
    )
    .join("");
  menu.querySelectorAll(".slash-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.getAttribute("data-slash-idx"));
      const item = state.slashMatches[idx];
      if (!item) return;
      const input = $("composer-input");
      input.value = `${item.cmd} `;
      hideSlashMenu();
      input.focus();
    });
  });
}

function bindEvents() {
  $("send-btn").addEventListener("click", () => sendMessage());
  $("stop-btn").addEventListener("click", triggerStop);
  $("topbar-stop-btn").addEventListener("click", triggerStop);
  $("new-chat-btn").addEventListener("click", startNewChat);
  $("export-btn").addEventListener("click", exportActiveSession);
  $("clear-btn").addEventListener("click", clearChat);
  $("inspector-toggle-btn").addEventListener("click", () => toggleInspector());
  $("vitals-chip-btn")?.addEventListener("click", () => { toggleInspector(true); switchInspectorTab("vitals"); });
  $("inspector-close-btn").addEventListener("click", () => toggleInspector(false));
  $("palette-open-btn").addEventListener("click", openPalette);
  $("topbar-cmd-btn")?.addEventListener("click", openPalette);
  $("guide-open-btn")?.addEventListener("click", () => $("guide-backdrop")?.classList.remove("hidden"));
  $("guide-close-btn")?.addEventListener("click", () => $("guide-backdrop")?.classList.add("hidden"));
  $("guide-backdrop")?.addEventListener("click", (e) => { if (e.target.id === "guide-backdrop") $("guide-backdrop")?.classList.add("hidden"); });
  $("engine-pill")?.addEventListener("click", (e) => {
    e.stopPropagation();
    if (state.modelPopoverOpen) closeModelPopover();
    else openModelPopover();
  });
  document.addEventListener("click", (e) => {
    if (!state.modelPopoverOpen) return;
    if (e.target.closest("#model-popover") || e.target.closest("#engine-pill")) return;
    closeModelPopover();
  });

  const toggleRail = (force) => {
    const rail = $("rail");
    if (!rail) return;
    const hide = typeof force === "boolean" ? force : !rail.classList.contains("collapsed");
    rail.classList.toggle("collapsed", hide);
    try { localStorage.setItem("kaku_rail_collapsed", hide ? "1" : "0"); } catch {}
  };
  $("rail-toggle-btn")?.addEventListener("click", () => toggleRail());
  try { if (localStorage.getItem("kaku_rail_collapsed") === "1") toggleRail(true); } catch {}

  const scroller = $("chat-scroll");
  const scrollBtn = $("scroll-bottom-btn");
  scroller?.addEventListener("scroll", () => {
    const dist = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
    scrollBtn?.classList.toggle("hidden", dist < 220);
  });
  scrollBtn?.addEventListener("click", () => scrollChatBottom(true));

  // Full-workspace drag & drop overlay
  const wsEl = document.querySelector(".workspace");
  const overlay = $("drop-overlay");
  let dragDepth = 0;
  wsEl?.addEventListener("dragenter", (e) => {
    if (!e.dataTransfer?.types?.includes("Files")) return;
    e.preventDefault();
    dragDepth++;
    overlay?.classList.remove("hidden");
  });
  wsEl?.addEventListener("dragover", (e) => {
    if (e.dataTransfer?.types?.includes("Files")) e.preventDefault();
  });
  wsEl?.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) overlay?.classList.add("hidden");
  });
  wsEl?.addEventListener("drop", (e) => {
    if (!e.dataTransfer?.files?.length) return;
    e.preventDefault();
    dragDepth = 0;
    overlay?.classList.add("hidden");
    attachComposerFile(e.dataTransfer.files[0]);
  });

  const attachInput = $("doc-file-input");
  $("attach-file-btn").addEventListener("click", () => attachInput.click());
  attachInput.addEventListener("change", () => {
    if (attachInput.files?.[0]) attachComposerFile(attachInput.files[0]);
    attachInput.value = "";
  });

  $("thread-search-input")?.addEventListener("input", (e) => {
    state.threadFilter = e.target.value || "";
    renderThreads();
  });

  const styleSel = $("style-select");
  if (styleSel) {
    styleSel.value = state.responseStyle;
    styleSel.addEventListener("change", (e) => {
      state.responseStyle = e.target.value || "balanced";
      try { localStorage.setItem("kaku_response_style", state.responseStyle); } catch {}
      showToast(`Style: ${styleSel.options[styleSel.selectedIndex].text}`, "ok");
    });
  }

  const composer = $("composer-input");
  composer.addEventListener("input", () => {
    autoResizeComposer();
    updateSlashMenu(composer.value);
  });
  composer.addEventListener("paste", (e) => {
    const items = e.clipboardData?.items || [];
    for (const item of items) {
      if (item.kind === "file" && item.type.startsWith("image/")) {
        e.preventDefault();
        const file = item.getAsFile();
        if (file) attachComposerFile(file);
        return;
      }
    }
  });
  composer.addEventListener("keydown", (e) => {
    if (state.slashMatches.length) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        state.slashIndex = (state.slashIndex + 1) % state.slashMatches.length;
        updateSlashMenu(composer.value);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        state.slashIndex = (state.slashIndex - 1 + state.slashMatches.length) % state.slashMatches.length;
        updateSlashMenu(composer.value);
        return;
      }
      if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) {
        const picked = state.slashMatches[state.slashIndex];
        if (picked) {
          e.preventDefault();
          if (e.key === "Tab") {
            composer.value = `${picked.cmd} `;
            hideSlashMenu();
          } else {
            composer.value = picked.cmd;
            hideSlashMenu();
            sendMessage();
          }
          return;
        }
      }
      if (e.key === "Escape") {
        e.preventDefault();
        hideSlashMenu();
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  $("speak-toggle")?.addEventListener("change", (e) => {
    try { localStorage.setItem("kaku_speak_reply", e.target.checked ? "1" : "0"); } catch {}
  });

  document.querySelectorAll(".insp-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchInspectorTab(btn.getAttribute("data-tab")));
  });

  $("study-query-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      $("study-search-btn")?.click();
    }
  });
  $("study-search-btn")?.addEventListener("click", async () => {
    const q = $("study-query-input").value.trim();
    if (!q) return showToast("Enter a topic to research", "error");
    const { ok, data } = await fetchJson("/api/study/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q }),
    });
    if (!ok) return showToast(data.error || "Study search unavailable", "error");
    showToast(`Gathered ${(data.sources || []).length} sources`, "ok");
    sendMessage(`Explain ${q} thoroughly using these study sources.`);
  });
  $("study-index-btn")?.addEventListener("click", () => { toggleInspector(true); switchInspectorTab("memory"); });

  const dz = $("media-dropzone");
  const fi = $("media-file-input");
  dz?.addEventListener("click", () => fi?.click());
  fi?.addEventListener("change", () => stageMediaFile(fi.files?.[0]));
  dz?.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz?.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz?.addEventListener("drop", (e) => { e.preventDefault(); dz.classList.remove("dragover"); stageMediaFile(e.dataTransfer?.files?.[0]); });

  $("builder-files-btn")?.addEventListener("click", () => { toggleInspector(true); switchInspectorTab("files"); });
  $("builder-scaffold-btn")?.addEventListener("click", () => { toggleInspector(true); switchInspectorTab("scaffold"); });
  $("builder-canvas-btn")?.addEventListener("click", () => { toggleInspector(true); switchInspectorTab("canvas"); });

  $("palette-backdrop").addEventListener("click", (e) => { if (e.target.id === "palette-backdrop") closePalette(); });
  $("palette-search").addEventListener("input", (e) => renderPaletteItems(e.target.value));
  $("palette-search").addEventListener("keydown", (e) => {
    const items = $("palette-list").querySelectorAll(".palette-item");
    if (!items.length) return;
    if (e.key === "ArrowDown") { e.preventDefault(); state.paletteIndex = (state.paletteIndex + 1) % items.length; }
    else if (e.key === "ArrowUp") { e.preventDefault(); state.paletteIndex = (state.paletteIndex - 1 + items.length) % items.length; }
    else if (e.key === "Enter") { e.preventDefault(); closePalette(); state.paletteItems[state.paletteIndex]?.run(); return; }
    items.forEach((el, i) => el.classList.toggle("selected", i === state.paletteIndex));
  });

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); return; }
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "c" && state.lastAssistantReply) {
      e.preventDefault();
      navigator.clipboard?.writeText(state.lastAssistantReply).then(() => showToast("Copied last reply", "ok")).catch(() => {});
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b") { e.preventDefault(); $("rail-toggle-btn")?.click(); return; }
    if (e.key === "Escape") {
      if (!$("guide-backdrop")?.classList.contains("hidden")) return $("guide-backdrop")?.classList.add("hidden");
      if (state.modelPopoverOpen) return closeModelPopover();
      if (!$("palette-backdrop").classList.contains("hidden")) return closePalette();
      if (state.speaking || state.busy) return triggerStop();
      if (state.inspectorOpen) return toggleInspector(false);
      return;
    }
    if (e.altKey && !e.ctrlKey && !e.metaKey && /^[1-4]$/.test(e.key)) { e.preventDefault(); selectMode(Number(e.key)); return; }
    const tag = document.activeElement?.tagName;
    if (e.key === "?" && tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") {
      e.preventDefault();
      $("guide-backdrop")?.classList.remove("hidden");
      return;
    }
    if (e.key === "/" && tag !== "INPUT" && tag !== "TEXTAREA") { e.preventDefault(); composer.focus(); }
  });
}

async function init() {
  hydrateStaticIcons();
  bindEvents();
  await loadModes();
  loadModels();
  await refreshStatus();
  await refreshTelemetry();
  refreshVitalsChip();
  await loadSessions();
  try {
    const savedTab = localStorage.getItem("kaku_inspector_tab");
    if (savedTab && ["canvas", "vitals", "files", "scaffold", "memory"].includes(savedTab)) {
      state.inspectorTab = savedTab;
      document.querySelectorAll(".insp-tab").forEach((el) => el.classList.toggle("active", el.getAttribute("data-tab") === savedTab));
    }
    if (localStorage.getItem("kaku_inspector_open") === "1") toggleInspector(true);
  } catch {}
  connectWebSocket();
  startSparklineLoop();
  // Visibility-aware, decoupled polling intervals eliminate background CPU/subprocess churn.
  // /ws/events already pushes mode_changed and model_status live, so status poll relaxes to 30s when open.
  setInterval(() => {
    if (document.hidden) return;
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) refreshStatus();
  }, 15000);
  setInterval(() => { if (!document.hidden) refreshStatus(); }, 30000);
  setInterval(() => { if (!document.hidden) refreshTelemetry(); }, 10000);
  setInterval(() => { if (!document.hidden) refreshVitalsChip(); }, 20000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      refreshStatus();
      refreshTelemetry();
      refreshVitalsChip();
    }
  });
}

init();
