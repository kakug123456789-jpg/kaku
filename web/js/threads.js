/**
 * KAKU Threads Controller (ES Module)
 * Persistent multi-thread history sidebar: list, filter, pin, rename, delete, export.
 */

import { icon } from "./icons.js";
import { escapeHtml } from "./markdown.js";

export function createThreadsController({
  $,
  state,
  fetchJson,
  showToast,
  updateEmptyState,
  appendUserMessage,
  appendAssistantMessage,
  scrollChatBottom,
}) {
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
    const visible = q
      ? state.sessions.filter((s) => String(s.title || "").toLowerCase().includes(q))
      : state.sessions;
    if (!visible.length) {
      el.innerHTML = q
        ? `<div class="empty-panel compact"><div class="empty-panel-icon">${icon("search", 13)}</div><div class="empty-panel-title">No matches</div><div class="empty-panel-desc">Try another keyword for “${escapeHtml(q)}”.</div></div>`
        : `<div class="empty-panel compact"><div class="empty-panel-icon">${icon("message", 13)}</div><div class="empty-panel-title">No threads yet</div><div class="empty-panel-desc">Start a chat and KAKU will save it locally here.</div></div>`;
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

  return { loadSessions, renderThreads, startNewChat, openSession, exportActiveSession };
}
