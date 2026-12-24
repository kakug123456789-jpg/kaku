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
import { createThreadsController } from "./threads.js";
import { createModelPickerController } from "./model_picker.js";
import { createInspectorController } from "./inspector.js";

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

const SLASH_COMMANDS = [
  { cmd: "/study", desc: "Switch to Scholar & research topic", run: async (arg) => { await selectMode(3); if (arg) sendMessage(arg); } },
  { cmd: "/prove", desc: "DeepSeek-R1 step-by-step proof / derivation", run: async (arg) => { await selectMode(3); sendMessage(arg ? `Prove step by step: ${arg}` : "Prove the key theorem for our current topic step by step."); } },
  { cmd: "/code", desc: "Switch to Builder (Code Studio)", run: async (arg) => { await selectMode(4); if (arg) sendMessage(arg); } },
  { cmd: "/voice", desc: "Switch to Assistant (Voice)", run: async (arg) => { await selectMode(2); if (arg) sendMessage(arg); } },
  { cmd: "/lock", desc: "Switch to Lockdown (Private text)", run: async () => { await selectMode(1); } },
  { cmd: "/summarize", desc: "Summarize our thread in tight bullets", run: () => sendMessage("Summarize this conversation in crisp key bullets and action items.") },
  { cmd: "/quiz", desc: "Flashcards from study notes + weak-area log (/quiz <topic>)", run: (arg) => runFlashcardQuiz(arg) },
  { cmd: "/weak-areas", desc: "Summarize under-practiced quiz & DSA topics", run: async () => { const r = await fetchJson("/api/study/weak-areas"); appendAssistantMessage(r.ok ? (r.data?.summary || "No weak areas yet.") : "Could not load weak areas."); } },
  { cmd: "/interview", desc: "Opt-in mock interview (/interview <topic> [easy|medium|hard])", run: (arg) => runMockInterview(arg) },
  { cmd: "/brief", desc: "Concise briefing of overdue, due-soon & stale goals", run: () => showGoalsBriefing(true) },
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
   Modular Controllers (Threads, Model Picker, Inspector & Canvas)
   ============================================================================ */
const { loadSessions, renderThreads, startNewChat, openSession, exportActiveSession } =
  createThreadsController({
    $,
    state,
    fetchJson,
    showToast,
    updateEmptyState,
    appendUserMessage,
    appendAssistantMessage,
    scrollChatBottom,
  });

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

const { loadModels, closeModelPopover, openModelPopover } =
  createModelPickerController({
    $,
    state,
    fetchJson,
    showToast,
    renderModeRail,
    updateActiveModeUI,
  });

async function refreshGoalNudge() {
  const slot = $("composer-nudge-slot");
  if (!slot) return;
  const { ok, data } = await fetchJson("/api/memory/usage-nudges").catch(() => ({ ok: false, data: {} }));
  const nudge = (ok && Array.isArray(data?.goal_nudges) && data.goal_nudges[0]) || null;
  if (!nudge) {
    slot.innerHTML = "";
    return;
  }
  const proj = nudge.linked_project ? ` <code>#${escapeHtml(nudge.linked_project)}</code>` : "";
  slot.innerHTML = `
    <div class="mp-nudge" role="status" style="flex-direction:row;align-items:center;justify-content:space-between;gap:8px;">
      <div class="mp-nudge-text">Open goal:${proj} ${escapeHtml(nudge.text)}</div>
      <div class="mp-nudge-actions" style="flex-shrink:0;">
        <button type="button" class="btn-ghost" id="goal-nudge-view">View</button>
        <button type="button" class="btn-ghost" id="goal-nudge-dismiss">Dismiss</button>
      </div>
    </div>`;
  $("goal-nudge-view")?.addEventListener("click", () => {
    toggleInspector(true);
    switchInspectorTab("memory");
  });
  $("goal-nudge-dismiss")?.addEventListener("click", async () => {
    await fetchJson("/api/memory/usage-nudges/dismiss", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dismiss_key: nudge.dismiss_key }),
    });
    slot.innerHTML = "";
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
  refreshGoalNudge();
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
async function runFlashcardQuiz(rawTopic) {
  const topic = String(rawTopic || state.lastUserPrompt || "Machine Learning fundamentals").trim().slice(0, 120);
  appendUserMessage(`/quiz ${topic}`);
  const msgEl = createStreamingAssistantMessage();
  const bodyEl = msgEl.querySelector(".stream-body");
  if (bodyEl) bodyEl.innerHTML = `<span class="ctx-note">Generating active-recall cards for <strong>${escapeHtml(topic)}</strong>...</span>`;
  const { ok, data } = await fetchJson("/api/study/quiz-generate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topic, count: 5 }),
  });
  if (!ok) {
    finalizeAssistantElement(msgEl, `Could not generate flashcards: ${data.error || "Unknown error"}`);
    return;
  }
  const srcNote = (data.sources || []).length
    ? `Grounded in: ${data.sources.map((s) => `<code>${escapeHtml(s)}</code>`).join(", ")}`
    : "No indexed local study notes matched — using core model knowledge.";
  const cardsHtml = (data.cards || [])
    .map(
      (c, i) => `
      <div class="goal-row" style="margin-top:8px;" data-quiz-card="${i}">
        <div style="font-size:13px;font-weight:500;">Q${i + 1}: ${escapeHtml(c.q)}</div>
        <div class="quiz-ans mono" style="display:none;font-size:12px;color:var(--text-secondary);margin-top:4px;white-space:pre-wrap;">${escapeHtml(c.a)}</div>
        <div class="code-header-actions" style="margin-top:6px;">
          <button type="button" class="btn-ghost" style="height:24px;padding:0 8px;" data-quiz-reveal="1">Reveal</button>
          <button type="button" class="btn-ghost" style="height:24px;padding:0 8px;color:var(--emerald);" data-quiz-mark="correct" data-quiz-q="${escapeHtml(c.q)}">Got it</button>
          <button type="button" class="btn-ghost" style="height:24px;padding:0 8px;color:var(--danger-text);" data-quiz-mark="incorrect" data-quiz-q="${escapeHtml(c.q)}">Missed</button>
        </div>
      </div>`
    )
    .join("");
  if (bodyEl) {
    bodyEl.innerHTML = `<div class="ctx-note">${srcNote}</div>${cardsHtml}<div class="ctx-note" style="margin-top:8px;">Self-report each card to update your Weak Areas list in Inspector → Memory.</div>`;
    bodyEl.querySelectorAll("[data-quiz-reveal]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ans = btn.closest("[data-quiz-card]")?.querySelector(".quiz-ans");
        if (ans) ans.style.display = ans.style.display === "none" ? "block" : "none";
      });
    });
    bodyEl.querySelectorAll("[data-quiz-mark]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const card = btn.closest("[data-quiz-card]");
        const outcome = btn.getAttribute("data-quiz-mark");
        const question = btn.getAttribute("data-quiz-q");
        const res = await fetchJson("/api/study/quiz-log", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ topic, question, outcome }),
        });
        if (res.ok) {
          card?.querySelectorAll("[data-quiz-mark]").forEach((b) => (b.disabled = true));
          showToast(`Logged as ${outcome === "correct" ? "Got it" : "Missed"}`, "ok");
        } else {
          showToast(res.data?.error || "Could not log attempt", "error");
        }
      });
    });
  }
  const tag = msgEl.querySelector(".msg-model-tag");
  if (tag) tag.textContent = data.model || "local";
  scrollChatBottom();
}

async function runMockInterview(rawArg) {
  const parts = String(rawArg || "").trim().split(/\s+/).filter(Boolean);
  let difficulty = "medium";
  if (parts.length && ["easy", "medium", "hard"].includes(parts[parts.length - 1].toLowerCase())) {
    difficulty = parts.pop().toLowerCase();
  }
  const topic = parts.join(" ") || "ML fundamentals";
  appendUserMessage(`/interview ${topic} ${difficulty}`);
  const msgEl = createStreamingAssistantMessage();
  const bodyEl = msgEl.querySelector(".stream-body");
  if (bodyEl) bodyEl.innerHTML = `<span class="ctx-note">Preparing a ${escapeHtml(difficulty)} mock interview question on <strong>${escapeHtml(topic)}</strong> (preferring deepseek-r1:8b)...</span>`;
  const { ok, data } = await fetchJson("/api/study/interview/question", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topic, difficulty }),
  });
  if (!ok) {
    finalizeAssistantElement(msgEl, `Mock interview unavailable: ${data.error || "Unknown error"}`);
    return;
  }
  const q = String(data.question || "");
  if (bodyEl) {
    bodyEl.innerHTML = `
      <div class="goal-row">
        <div class="mono" style="font-size:10px;color:var(--accent);">MOCK INTERVIEW · ${escapeHtml(topic)} · ${escapeHtml(difficulty)} (avoided ${data.avoided_repeats || 0} repeat(s))</div>
        <div style="font-size:13.5px;margin-top:6px;">${escapeHtml(q)}</div>
        <textarea class="insp-textarea" style="min-height:76px;margin-top:8px;" placeholder="Type your answer (or dictate via voice)..." data-int-ans="1"></textarea>
        <div class="code-header-actions" style="margin-top:6px;">
          <button type="button" class="btn-primary-sm" data-int-submit="1">Evaluate Answer</button>
        </div>
        <div class="int-feedback" style="margin-top:8px;"></div>
      </div>`;
    bodyEl.querySelector("[data-int-submit]")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const answer = bodyEl.querySelector("[data-int-ans]")?.value.trim() || "";
      if (!answer) return showToast("Enter an answer first", "error");
      btn.disabled = true;
      const fb = bodyEl.querySelector(".int-feedback");
      if (fb) fb.innerHTML = `<span class="ctx-note">Evaluating with ${escapeHtml(data.model || "deepseek-r1:8b")}...</span>`;
      const ev = await fetchJson("/api/study/interview/evaluate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ topic, difficulty, question: q, answer }),
      });
      if (!ev.ok) {
        btn.disabled = false;
        if (fb) fb.textContent = ev.data?.error || "Evaluation failed.";
        return;
      }
      if (fb) fb.innerHTML = `<div class="md">${renderMarkdown(ev.data?.feedback || "")}</div><div class="ctx-note" style="margin-top:4px;">Attempt logged to Inspector → Memory (repeat tracked).</div>`;
      scrollChatBottom();
    });
  }
  const tag = msgEl.querySelector(".msg-model-tag");
  if (tag) tag.textContent = data.model || "deepseek-r1:8b";
  scrollChatBottom();
}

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
    let rafId = null;
    const cancelPaint = () => {
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
    };
    const schedulePaint = () => {
      if (rafId !== null || !mdSlot) return;
      rafId = requestAnimationFrame(() => {
        rafId = null;
        if (!finalized && mdSlot) {
          mdSlot.innerHTML = renderMarkdown(accum) + `<span class="stream-caret"></span>`;
          scrollChatBottom();
        }
      });
    };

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
          schedulePaint();
        } else if (evName === "token") {
          accum += payload.text || "";
          schedulePaint();
        } else if (evName === "done") {
          finalized = true;
          cancelPaint();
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
          cancelPaint();
          finalizeAssistantElement(assistantEl, payload.error || "Stream error.");
        }
      }
    }
    cancelPaint();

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

const { openInCanvas, toggleInspector, switchInspectorTab, refreshInspectorTab } =
  createInspectorController({
    $,
    state,
    fetchJson,
    showToast,
    updateVitalsChip,
    refreshTelemetry,
    refreshVitalsChip,
    refreshStatus,
    appendSystemEvent,
  });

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
      if (msg.event === "goal_reminder" && msg.goal) {
        showToast(`Reminder: ${msg.goal.text}`, "ok");
        if (state.inspectorOpen && state.inspectorTab === "memory") refreshInspectorTab();
      }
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
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "m") {
      e.preventDefault();
      fetchJson("/api/vitals/wake-word", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: false }),
      }).then(() => showToast("Wake-word listening OFF (Ctrl+Shift+M)", "ok")).catch(() => {});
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

async function showGoalsBriefing(explicit = false) {
  const { ok, data } = await fetchJson("/api/goals/brief").catch(() => ({ ok: false, data: {} }));
  const brief = (ok && data?.brief) || "";
  if (brief) {
    appendAssistantMessage(brief, { model: "goals-brief", fromHistory: true });
  } else if (explicit) {
    appendSystemEvent("No overdue, upcoming, or stale goals right now.");
  }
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
  // One-time concise briefing only on fresh session (never interrupting mid-conversation)
  if (!$("chat-container")?.querySelector(".msg")) {
    showGoalsBriefing(false);
  }
  refreshGoalNudge();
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
