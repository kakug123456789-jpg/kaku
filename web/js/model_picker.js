/**
 * KAKU Model Picker Controller (ES Module)
 * Interactive floating popover for switching and inspecting Ollama models per mode.
 */

import { icon } from "./icons.js";
import { escapeHtml } from "./markdown.js";

export function createModelPickerController({
  $,
  state,
  fetchJson,
  showToast,
  renderModeRail,
  updateActiveModeUI,
}) {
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

  async function loadNudges() {
    const { ok, data } = await fetchJson("/api/memory/usage-nudges").catch(() => ({ ok: false, data: {} }));
    state.usageSuggestions = (ok && Array.isArray(data.suggestions)) ? data.suggestions : [];
  }

  async function openModelPopover(modeId = null) {
    state.modelPopoverModeId = modeId || state.activeMode?.id || 1;
    state.modelPopoverOpen = true;
    $("engine-pill")?.setAttribute("aria-expanded", "true");
    $("engine-pill")?.classList.add("open");
    $("model-popover")?.classList.remove("hidden");
    renderModelPopover();
    if (!state.chatModels.length) await loadModels();
    await loadNudges();
    if (state.modelPopoverOpen) renderModelPopover();
  }

  async function chooseModeModel(modeId, modelName, forceRam = false) {
    const { ok, data } = await fetchJson("/api/modes/model", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: modeId, model: modelName, force_ram: forceRam }),
    });
    if (data?.ram_warning) {
      state.ramWarning = { modeId, modelName, ...data };
      renderModelPopover();
      return;
    }
    state.ramWarning = null;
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

    const suggestion = (state.usageSuggestions || []).find((s) => s.mode_id === targetMode.id);
    const nudgeHtml = suggestion
      ? `<div class="mp-nudge" role="status">
          <div class="mp-nudge-text">Switched Mode ${suggestion.mode_id} to <code>${escapeHtml(suggestion.suggested_model)}</code> ${suggestion.count}× — set as default?</div>
          <div class="mp-nudge-actions">
            <button type="button" class="btn-primary-sm" id="mp-nudge-apply">Set Default</button>
            <button type="button" class="btn-ghost" id="mp-nudge-dismiss">Dismiss</button>
          </div>
        </div>`
      : "";

    const ramWarn = state.ramWarning;
    const ramWarnHtml = ramWarn
      ? `<div class="mp-nudge" role="alert" style="border-color:var(--amber);">
          <div class="mp-nudge-text">${escapeHtml(ramWarn.message || "Low RAM warning before loading heavy model.")}</div>
          <div class="mp-nudge-actions">
            <button type="button" class="btn-primary-sm" id="mp-ram-fallback">Use ${escapeHtml(ramWarn.fallback_model || "llama3.2:3b")}</button>
            <button type="button" class="btn-ghost" id="mp-ram-proceed">Proceed Anyway</button>
          </div>
        </div>`
      : "";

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
      ${ramWarnHtml}
      ${nudgeHtml}
      <div class="mp-list">${cards}</div>
      ${bgHtml}`;

    $("mp-close-btn")?.addEventListener("click", closeModelPopover);
    $("mp-reset-btn")?.addEventListener("click", () => chooseModeModel(targetMode.id, ""));
    $("mp-ram-fallback")?.addEventListener("click", () => chooseModeModel(ramWarn.modeId, ramWarn.fallback_model || "llama3.2:3b", true));
    $("mp-ram-proceed")?.addEventListener("click", () => chooseModeModel(ramWarn.modeId, ramWarn.modelName, true));
    $("mp-nudge-apply")?.addEventListener("click", async () => {
      await fetchJson("/api/memory/usage-nudges/dismiss", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: suggestion.mode_id, model: suggestion.suggested_model }),
      });
      state.usageSuggestions = (state.usageSuggestions || []).filter((s) => s !== suggestion);
      await chooseModeModel(suggestion.mode_id, suggestion.suggested_model);
    });
    $("mp-nudge-dismiss")?.addEventListener("click", async () => {
      await fetchJson("/api/memory/usage-nudges/dismiss", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: suggestion.mode_id, model: suggestion.suggested_model }),
      });
      state.usageSuggestions = (state.usageSuggestions || []).filter((s) => s !== suggestion);
      renderModelPopover();
    });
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

  return { loadModels, closeModelPopover, openModelPopover, chooseModeModel, renderModelPopover };
}
