/**
 * KAKU Inspector & Live Canvas Controller (ES Module)
 * Manages Canvas live preview, Vitals & Self-Heal, Apps, Files (+ git diff), Scaffold, and Memory tabs.
 */

import { icon } from "./icons.js";
import { escapeHtml } from "./markdown.js";

const LANG_EXT = {
  python: "py", py: "py", javascript: "js", js: "js", typescript: "ts", ts: "ts",
  html: "html", htm: "html", svg: "svg", css: "css", json: "json", yaml: "yaml",
  yml: "yml", java: "java", cpp: "cpp", c: "c", go: "go", rust: "rs", rs: "rs",
  sql: "sql", bash: "sh", sh: "sh", markdown: "md", md: "md", xml: "xml",
};

export function createInspectorController({
  $,
  state,
  fetchJson,
  showToast,
  updateVitalsChip,
  refreshTelemetry,
  refreshVitalsChip,
  refreshStatus,
  appendSystemEvent,
}) {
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

  let _tabReqSeq = 0;

  function _animateTabSwap(body) {
    if (!body) return;
    body.classList.remove("tab-entering");
    void body.offsetWidth;
    body.classList.add("tab-entering");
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
    const reqId = ++_tabReqSeq;
    const isStale = () => reqId !== _tabReqSeq;
    const tab = state.inspectorTab;
    _animateTabSwap(body);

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
              ? `<div class="empty-panel"><div class="empty-panel-icon">${icon("eye", 16)}</div><div class="empty-panel-title">Live Canvas is empty</div><div class="empty-panel-desc">Send any code block to Canvas to edit, download, or live-preview HTML/SVG in a sandboxed frame.</div></div>`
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
      if (isStale()) return;
      if (!ok) {
        body.innerHTML = `<div class="insp-card"><span class="ctx-note">Vitals unavailable.</span></div>`;
        return;
      }
      updateVitalsChip(data.score);
      const o = data.organs || {};
      const gpuStr = o.gpu?.available ? `${o.gpu.used_mb}/${o.gpu.total_mb} MB (${o.gpu.used_pct}%)` : "CPU fallback";
      const rt = o.brain?.routing || {};
      const adaptiveOn = o.brain?.adaptive_routing_enabled !== false;
      const rtLabel = rt.selected_model
        ? `${rt.tier || "normal"} → ${rt.selected_model} (${(rt.source || "default").replace(/_/g, " ")})`
        : "awaiting query";
      const vad = o.ears?.vad || {};
      const vadText = vad.threshold != null
        ? `${vad.threshold} RMS · ${vad.mode || "adaptive"}${vad.ambient_rms != null ? ` (floor ${vad.ambient_rms})` : ""}`
        : "standby";
      const sc = o.study_cache || {};
      const scText = sc.last_ttl_s != null
        ? `${sc.last_ttl_s}s (${sc.last_tier || "default"}) · ${sc.hits ?? 0}h/${sc.misses ?? 0}m`
        : "idle";
      const iu = o.brain?.idle_unload || {};
      const iuIdle = iu.idle_seconds != null ? `${Math.round(iu.idle_seconds / 60)}m idle` : "unused";
      const iuText = iu.last_unloaded_model
        ? `unloaded ${iu.last_unloaded_model} (${iu.unload_count}×) · limit ${iu.idle_unload_minutes || 15}m`
        : `${iu.loaded_model || "none"} · ${iuIdle} / ${iu.idle_unload_minutes || 15}m`;
      const wwRes = await fetchJson("/api/vitals/wake-word").catch(() => ({ ok: false, data: {} }));
      const ww = wwRes.ok ? wwRes.data : { enabled: false, engine: "unavailable", note: "Unavailable" };
      if (isStale()) return;
      const tone = data.score >= 80 ? "var(--emerald)" : data.score >= 50 ? "var(--amber)" : "var(--danger)";
      body.innerHTML = `
        <div class="insp-card">
          <div class="insp-row"><span class="insp-field-label">Health Score</span><span class="mono" style="font-size:16px;font-weight:700;color:${tone};">${data.score}% · ${escapeHtml(data.status)}</span></div>
          ${(data.issues || []).length ? `<div class="ctx-note" style="color:var(--amber);">${data.issues.map((x) => `• ${escapeHtml(x)}`).join("<br/>")}</div>` : `<span class="ctx-note">All internal organs nominal.</span>`}
        </div>
        <div class="insp-card">
          <div class="insp-row"><span class="insp-field-label">Brain (LLM)</span><span class="mono" style="font-size:10.5px;">${o.brain?.ok ? "OK" : "DOWN"} · ${escapeHtml(o.brain?.circuit_breaker || "closed")}</span></div>
          <div class="insp-row"><span class="insp-field-label">Idle Unload</span><span class="mono" style="font-size:9.8px;">${escapeHtml(iuText)}</span></div>
          <div class="insp-row"><span class="insp-field-label">Adaptive Route</span><button type="button" class="btn-ghost" id="vitals-adaptive-btn" style="height:22px;padding:0 8px;font-size:10px;">${adaptiveOn ? "ON" : "OFF"}</button></div>
          <div class="ctx-note mono" style="font-size:10px;">${escapeHtml(rtLabel)}</div>
          <div class="insp-row"><span class="insp-field-label">GPU VRAM</span><span class="mono" style="font-size:10.5px;">${escapeHtml(gpuStr)}</span></div>
          ${o.gpu?.cpu_fallback_note ? `<div class="ctx-note mono" style="font-size:9.5px;color:var(--amber);">${escapeHtml(o.gpu.cpu_fallback_note)}</div>` : ""}
          <div class="insp-row"><span class="insp-field-label">Ears / STT</span><span class="mono" style="font-size:10.5px;">${escapeHtml(o.ears?.stt_device || "standby")} · ${o.ears?.audio_nodes ?? 0} node</span></div>
          <div class="insp-row"><span class="insp-field-label">VAD Gate</span><span class="mono" style="font-size:10px;">${escapeHtml(vadText)}</span></div>
          <div class="insp-row" style="gap:6px;">
            <input type="number" class="insp-input" id="vitals-vad-input" min="45" max="1800" step="5" placeholder="Auto (45–1800)" value="${vad.override ?? ""}" style="height:24px;font-size:10.5px;" />
            <button type="button" class="btn-ghost" id="vitals-vad-set-btn" style="height:24px;padding:0 8px;font-size:10px;">Set</button>
            <button type="button" class="btn-ghost" id="vitals-vad-auto-btn" style="height:24px;padding:0 8px;font-size:10px;">Auto</button>
          </div>
          <div class="insp-row"><span class="insp-field-label">Watchdog</span><span class="mono" style="font-size:10.5px;">${o.ears?.watchdog_recoveries ?? 0} recoveries</span></div>
          <div class="insp-row"><span class="insp-field-label">Voice (TTS)</span><span class="mono" style="font-size:10.5px;">${o.voice?.ok ? "READY" : "MISSING"} · WASAPI</span></div>
          <div class="insp-row"><span class="insp-field-label">Memory (DB)</span><span class="mono" style="font-size:10.5px;">${escapeHtml(o.memory?.integrity || "?")} · ${escapeHtml(o.memory?.journal_mode || "")}</span></div>
          <div class="insp-row"><span class="insp-field-label">Scholar Cache</span><span class="mono" style="font-size:10px;">${escapeHtml(scText)}</span></div>
          <div class="insp-row" style="gap:6px;">
            <input type="number" class="insp-input" id="vitals-ttl-input" min="10" max="86400" step="30" placeholder="Auto TTL (s)" value="${sc.override_ttl_s ?? ""}" style="height:24px;font-size:10.5px;" />
            <button type="button" class="btn-ghost" id="vitals-ttl-set-btn" style="height:24px;padding:0 8px;font-size:10px;">Set</button>
            <button type="button" class="btn-ghost" id="vitals-ttl-auto-btn" style="height:24px;padding:0 8px;font-size:10px;">Auto</button>
          </div>
          <div class="insp-row"><span class="insp-field-label">Wake Word</span><button type="button" class="btn-ghost" id="vitals-ww-btn" style="height:22px;padding:0 8px;font-size:10px;color:${ww.enabled ? "var(--emerald)" : "var(--text-secondary)"};">${ww.enabled ? "ON (Kill: Ctrl+Shift+M)" : "OFF (Opt-in)"}</button></div>
          <div class="ctx-note mono" style="font-size:9.5px;">${escapeHtml(ww.engine || "unavailable")} · ${escapeHtml(ww.note || "")}</div>
          ${ww.false_positive_note ? `<div class="ctx-note mono" style="font-size:9.5px;color:var(--text-muted);">${escapeHtml(ww.false_positive_note)}</div>` : ""}
          <div class="insp-row"><span class="insp-field-label">Free RAM</span><span class="mono" style="font-size:10.5px;">${o.resources?.ram_free_gb ?? "—"} GB</span></div>
          <div class="insp-row"><span class="insp-field-label">Disk Free</span><span class="mono" style="font-size:10.5px;">${o.resources?.disk_free_gb ?? 0} GB</span></div>
        </div>
        <button type="button" class="btn-primary-sm" id="vitals-heal-btn">Run Self-Heal &amp; Backup</button>
        <div id="vitals-heal-log" class="ctx-note"></div>`;
      $("vitals-ww-btn")?.addEventListener("click", async () => {
        const next = !ww.enabled;
        const { ok: wOk, data: wData } = await fetchJson("/api/vitals/wake-word", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: next }),
        });
        if (!wOk) return showToast(wData?.error || "Wake-word toggle blocked", "error");
        showToast(next ? `Wake-word enabled (${wData.engine})` : "Wake-word killed (OFF)", "ok");
        refreshInspectorTab();
      });
      $("vitals-adaptive-btn")?.addEventListener("click", async () => {
        const next = !adaptiveOn;
        const { ok: tOk } = await fetchJson("/api/vitals/adaptive-routing", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: next }),
        });
        showToast(tOk ? `Adaptive routing ${next ? "enabled" : "disabled"}` : "Update failed", tOk ? "ok" : "error");
        if (tOk) refreshInspectorTab();
      });
      $("vitals-vad-set-btn")?.addEventListener("click", async () => {
        const raw = Number($("vitals-vad-input")?.value);
        if (!Number.isFinite(raw) || raw < 45 || raw > 1800) return showToast("Enter 45–1800 RMS", "error");
        const { ok: vOk } = await fetchJson("/api/vitals/vad", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ override: raw }),
        });
        showToast(vOk ? `VAD locked to ${raw} RMS` : "VAD update failed", vOk ? "ok" : "error");
        if (vOk) refreshInspectorTab();
      });
      $("vitals-vad-auto-btn")?.addEventListener("click", async () => {
        const { ok: vOk } = await fetchJson("/api/vitals/vad", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ override: null }),
        });
        showToast(vOk ? "VAD set to adaptive auto" : "VAD update failed", vOk ? "ok" : "error");
        if (vOk) refreshInspectorTab();
      });
      $("vitals-ttl-set-btn")?.addEventListener("click", async () => {
        const raw = Number($("vitals-ttl-input")?.value);
        if (!Number.isFinite(raw) || raw < 10 || raw > 86400) return showToast("Enter 10–86400 seconds", "error");
        const { ok: cOk } = await fetchJson("/api/vitals/study-cache", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ttl_s: raw }),
        });
        showToast(cOk ? `Scholar cache locked to ${raw}s` : "Update failed", cOk ? "ok" : "error");
        if (cOk) refreshInspectorTab();
      });
      $("vitals-ttl-auto-btn")?.addEventListener("click", async () => {
        const { ok: cOk } = await fetchJson("/api/vitals/study-cache", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ttl_s: null }),
        });
        showToast(cOk ? "Scholar cache set to adaptive TTL" : "Update failed", cOk ? "ok" : "error");
        if (cOk) refreshInspectorTab();
      });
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
      if (isStale()) return;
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
        <div class="insp-list">${entries.length ? entries.map((e) => `<button type="button" class="insp-item" data-file-path="${escapeHtml(e.path)}" data-is-dir="${e.is_dir}"><span class="insp-item-name">${icon(e.is_dir ? "folder" : "file", 13)}<span>${escapeHtml(e.name)}</span></span><span class="mono" style="font-size:10px;color:var(--text-muted);">${e.is_dir ? "DIR" : `${e.size_kb} KB`}</span></button>`).join("") : `<div class="empty-panel compact"><div class="empty-panel-icon">${icon("folder", 14)}</div><div class="empty-panel-title">Folder is empty</div><div class="empty-panel-desc">${canWrite ? "Click + File above or switch to Scaffold to create a project." : "No files found in this directory."}</div></div>`}</div>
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
    const rag = mem.rag || {};
    const ragText = rag.cosine_weight != null
      ? `cos ${rag.cosine_weight} · rec ${rag.recency_weight} · kw ${rag.keyword_weight} (${rag.recency_half_life_days}d)`
      : "pure cosine";
    const factsRes = await fetchJson("/api/memory/facts").catch(() => ({ ok: false, data: { facts: [] } }));
    const facts = (factsRes.ok && factsRes.data?.facts) || [];
    const nudgeRes = await fetchJson("/api/memory/usage-nudges").catch(() => ({ ok: false, data: { counts: [], suggestions: [] } }));
    const usageCounts = (nudgeRes.ok && nudgeRes.data?.counts) || [];
    const usageSuggestions = (nudgeRes.ok && nudgeRes.data?.suggestions) || [];
    const goalsRes = await fetchJson("/api/goals").catch(() => ({ ok: false, data: { goals: [] } }));
    const goals = (goalsRes.ok && goalsRes.data?.goals) || [];
    const remRes = await fetchJson("/api/goals/reminders/status").catch(() => ({ ok: false, data: { enabled: true } }));
    const remOn = remRes.ok ? remRes.data?.enabled !== false : true;
    const plansRes = await fetchJson("/api/plans").catch(() => ({ ok: false, data: { plans: [] } }));
    const plans = (plansRes.ok && plansRes.data?.plans) || [];
    const calRes = await fetchJson("/api/goals/calendar").catch(() => ({ ok: false, data: { folder: "", events: [] } }));
    const calFolder = (calRes.ok && calRes.data?.folder) || "";
    const calEvents = (calRes.ok && calRes.data?.events) || [];
    const studyRes = await fetchJson("/api/memory/study-sources").catch(() => ({ ok: false, data: { sources: [], folders: [], pypdf_available: false } }));
    const studySources = (studyRes.ok && studyRes.data?.sources) || [];
    const studyFolders = (studyRes.ok && studyRes.data?.folders) || [];
    const hasPypdf = Boolean(studyRes.ok && studyRes.data?.pypdf_available);
    const weakRes = await fetchJson("/api/study/weak-areas").catch(() => ({ ok: false, data: { weak_areas: [] } }));
    const weakAreas = (weakRes.ok && weakRes.data?.weak_areas) || [];
    const dsaRes = await fetchJson("/api/study/dsa").catch(() => ({ ok: false, data: { logs: [] } }));
    const dsaLogs = (dsaRes.ok && dsaRes.data?.logs) || [];
    const portRes = await fetchJson("/api/goals/portfolio").catch(() => ({ ok: false, data: { projects: [] } }));
    const portfolioProjects = (portRes.ok && portRes.data?.projects) || [];
    const intRes = await fetchJson("/api/study/interviews").catch(() => ({ ok: false, data: { interviews: [] } }));
    const interviews = (intRes.ok && intRes.data?.interviews) || [];
    if (isStale()) return;
    body.innerHTML = `
      <div class="insp-card">
        <div class="insp-row">
          <span class="insp-field-label">Active Goals (${goals.filter((g) => g.status === "open" || g.status === "in_progress").length})</span>
          <button type="button" class="btn-ghost" id="goals-rem-toggle" style="height:22px;padding:0 8px;font-size:10px;" title="Native Windows Toast reminders (fires while KAKU is running)">Toasts: ${remOn ? "ON" : "OFF"}</button>
        </div>
        <div class="insp-list" id="goals-list">
          ${
            goals.length
              ? goals
                  .map((g) => {
                    const dueLabel = g.due_at ? g.due_at.replace("T", " ").slice(0, 16) : "";
                    const meta = [g.linked_project ? `#${escapeHtml(g.linked_project)}` : "", dueLabel ? `due ${escapeHtml(dueLabel)}` : ""].filter(Boolean).join(" · ");
                    return `<div class="goal-row ${escapeHtml(g.status)}">
                      <div class="goal-row-main">
                        <span class="goal-text">${escapeHtml(g.text)}</span>
                        ${meta ? `<span class="goal-meta mono">${meta}</span>` : ""}
                      </div>
                      <div class="goal-row-controls">
                        <select class="goal-status-select" data-goal-status="${escapeHtml(g.id)}" aria-label="Goal status">
                          ${["open", "in_progress", "done", "dropped"].map((st) => `<option value="${st}" ${g.status === st ? "selected" : ""}>${st.replace("_", " ")}</option>`).join("")}
                        </select>
                        <button type="button" class="thread-del-btn" style="opacity:0.85;" data-del-goal="${escapeHtml(g.id)}" title="Delete goal">${icon("close", 11)}</button>
                      </div>
                    </div>`;
                  })
                  .join("")
              : `<div class="empty-panel compact"><div class="empty-panel-icon">${icon("check", 14)}</div><div class="empty-panel-title">No goals tracked yet</div><div class="empty-panel-desc">Say “add a goal: …” in chat or create one below to track across sessions.</div></div>`
          }
        </div>
        <input type="text" class="insp-input" id="goal-text-input" placeholder="Goal (e.g. Fix VAD threshold bug)" />
        <div class="goal-form-row">
          <input type="text" class="insp-input" id="goal-proj-input" placeholder="Project (e.g. KAKU)" />
          <input type="datetime-local" class="insp-input" id="goal-due-input" aria-label="Optional due date" />
        </div>
        <button type="button" class="btn-primary-sm" id="goal-add-btn">Add Goal</button>
      </div>
      <div class="insp-card">
        <div class="insp-row"><span class="insp-field-label">Embed Model</span><span class="mono" style="font-size:10.5px;">${escapeHtml(state.status?.embedding_model || "nomic-embed-text:v1.5")}</span></div>
        <div class="insp-row"><span class="insp-field-label">Stored Vectors</span><span class="mono">${mem.semantic_vectors ?? 0}</span></div>
        <div class="insp-row"><span class="insp-field-label">Messages</span><span class="mono">${mem.total_messages ?? 0}</span></div>
        <div class="insp-row"><span class="insp-field-label">Sessions</span><span class="mono">${mem.total_sessions ?? 0}</span></div>
        <div class="insp-row"><span class="insp-field-label">RAG Rerank</span><span class="mono" style="font-size:9.8px;color:var(--text-secondary);">${escapeHtml(ragText)}</span></div>
      </div>
      <div class="insp-card">
        <div class="insp-row">
          <span class="insp-field-label">Calendar (.ics · Read-Only)</span>
          ${calFolder ? `<button type="button" class="btn-ghost" id="cal-clear-btn" style="height:22px;padding:0 8px;font-size:10px;">Clear</button>` : ""}
        </div>
        ${
          calEvents.length
            ? calEvents.slice(0, 5).map((e) => `<div class="insp-row"><span style="font-size:11px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(e.summary)}</span><span class="mono" style="font-size:9.5px;color:var(--text-muted);flex-shrink:0;">${escapeHtml((e.start || "").replace("T", " ").slice(5, 16))}</span></div>`).join("")
            : `<span class="ctx-note">${calFolder ? "No upcoming events in next 7 days." : "Point at a local folder of exported .ics files (zero cloud sync)."}</span>`
        }
        <div class="insp-row" style="gap:6px;">
          <input type="text" class="insp-input" id="cal-folder-input" placeholder="e.g. D:\\calendars" value="${escapeHtml(calFolder)}" style="height:25px;font-size:10.5px;" />
          <button type="button" class="btn-ghost" id="cal-save-btn" style="height:25px;padding:0 8px;font-size:10px;">Watch</button>
        </div>
      </div>
      <div class="insp-card">
        <span class="insp-field-label">Task Plans (${plans.length})</span>
        ${
          plans.length
            ? plans.slice(0, 4).map((p) => {
                const stepsHtml = (p.steps || []).map((st, idx) => `<div class="mono" style="font-size:10px;color:${st.status === "done" ? "var(--emerald)" : st.status === "failed" ? "var(--danger-text)" : "var(--text-secondary)"};">${idx + 1}. [${escapeHtml(st.status)}] ${escapeHtml(st.title)}</div>`).join("");
                const canApprove = p.status === "proposed";
                const canStep = ["approved", "running", "paused"].includes(p.status) && p.current_step < (p.steps || []).length;
                return `<div class="goal-row">
                  <div class="insp-row"><span class="mono" style="font-size:10px;color:var(--accent);">${escapeHtml(p.id)} · ${escapeHtml(p.status)}</span><button type="button" class="thread-del-btn" style="opacity:0.85;" data-del-plan="${escapeHtml(p.id)}" title="Delete plan">${icon("close", 11)}</button></div>
                  ${stepsHtml}
                  <div class="code-header-actions" style="margin-top:4px;">
                    ${canApprove ? `<button type="button" class="btn-primary-sm" style="height:24px;padding:0 8px;" data-approve-plan="${escapeHtml(p.id)}">Approve</button>` : ""}
                    ${canApprove ? `<button type="button" class="btn-ghost" style="height:24px;padding:0 8px;" data-edit-plan="${escapeHtml(p.id)}">Edit</button>` : ""}
                    ${canStep ? `<button type="button" class="btn-primary-sm" style="height:24px;padding:0 8px;" data-step-plan="${escapeHtml(p.id)}">${p.status === "paused" ? "Resume" : "Next Step"}</button>` : ""}
                    ${p.status !== "cancelled" && p.status !== "completed" ? `<button type="button" class="btn-ghost" style="height:24px;padding:0 8px;" data-cancel-plan="${escapeHtml(p.id)}">Cancel</button>` : ""}
                  </div>
                </div>`;
              }).join("")
            : `<span class="ctx-note">Multi-step Builder requests propose an editable plan here before touching files.</span>`
        }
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
              : `<div class="empty-panel compact"><div class="empty-panel-icon">${icon("database", 14)}</div><div class="empty-panel-title">No saved memories</div><div class="empty-panel-desc">Say “remember that …” in chat or add a fact below for long-term recall.</div></div>`
          }
        </div>
        <input type="text" class="insp-input" id="fact-key" placeholder="Label (e.g. goal, major)" />
        <input type="text" class="insp-input" id="fact-val" placeholder="What KAKU should remember..." />
        <button type="button" class="btn-primary-sm" id="fact-add-btn">Save Memory</button>
      </div>
      <div class="insp-card">
        <div class="insp-row">
          <span class="insp-field-label">Study Notes &amp; RAG (${studySources.length})</span>
          ${studyFolders.length ? `<button type="button" class="btn-ghost" id="rag-reindex-all-btn" style="height:22px;padding:0 8px;font-size:10px;">Re-index</button>` : ""}
        </div>
        <div class="insp-list" id="study-sources-list">
          ${
            studySources.length
              ? studySources.slice(0, 18).map((s) => `<div class="insp-item"><span class="insp-item-name" style="flex-direction:column;align-items:flex-start;gap:1px;"><span class="mono" style="font-size:9.5px;color:var(--accent);">${escapeHtml(s.source_type)} · ${s.chunks} chunk(s)</span><span style="font-size:11px;word-break:break-all;">${escapeHtml(s.source)}</span></span><button type="button" class="thread-del-btn" style="opacity:0.85;" data-del-src="${escapeHtml(s.source)}" data-del-src-type="${escapeHtml(s.source_type)}" title="Remove from RAG">${icon("close", 11)}</button></div>`).join("")
              : `<span class="ctx-note">No study notes, notebooks, or papers indexed yet.</span>`
          }
        </div>
        ${studyFolders.length ? `<span class="mono" style="font-size:9.5px;color:var(--text-muted);word-break:break-all;">Folders: ${studyFolders.map((f) => escapeHtml(f)).join(" · ")}</span>` : ""}
        <input type="text" class="insp-input" id="rag-path" placeholder="Folder/file path (.md, .txt, .py, .ipynb, .pdf)" />
        <button type="button" class="btn-primary-sm" id="rag-index-btn">Index Study Material</button>
        ${hasPypdf ? "" : `<span class="ctx-note">PDF extraction needs optional <code>pypdf</code>; text/markdown/notebooks index offline now.</span>`}
        <div class="insp-row" style="margin-top:6px;">
          <input type="text" class="insp-input" id="paper-src-input" placeholder="arXiv URL/ID or local PDF path" style="flex:1;" />
          <button type="button" class="btn-ghost" id="paper-sum-btn" style="height:30px;padding:0 9px;">Summarize</button>
        </div>
        <div id="paper-sum-out" class="ctx-note"></div>
      </div>
      <div class="insp-card">
        <span class="insp-field-label">Projects Portfolio (${portfolioProjects.length})</span>
        <div class="insp-list">
          ${
            portfolioProjects.length
              ? portfolioProjects.map((p) => {
                  const last = p.last_activity ? String(p.last_activity).replace("T", " ").slice(0, 10) : "—";
                  const nextUp = (p.open_items || []).slice(0, 2).map((t) => escapeHtml(t)).join(" · ");
                  return `<div class="goal-row">
                    <div class="insp-row"><span style="font-size:12px;font-weight:500;">#${escapeHtml(p.project)}</span><span class="mono" style="font-size:10px;color:var(--text-muted);">${p.done} done · ${p.open} open</span></div>
                    <span class="mono" style="font-size:9.5px;color:var(--text-muted);">Last activity: ${escapeHtml(last)}</span>
                    ${nextUp ? `<span style="font-size:11px;color:var(--text-secondary);">Open: ${nextUp}</span>` : ""}
                  </div>`;
                }).join("")
              : `<span class="ctx-note">Tag any goal with a <code>#project</code> name above to roll it up here.</span>`
          }
        </div>
      </div>
      <div class="insp-card">
        <div class="insp-row">
          <span class="insp-field-label">Weak Areas (${weakAreas.length})</span>
          <span class="mono" style="font-size:9.5px;color:var(--text-muted);">/quiz · /weak-areas</span>
        </div>
        ${
          weakAreas.length
            ? weakAreas.slice(0, 10).map((w) => `<div class="insp-row"><span style="font-size:11.5px;">${escapeHtml(w.topic)} <span class="mono" style="font-size:9.5px;color:var(--text-muted);">[${escapeHtml(w.source)}]</span></span><span class="mono" style="font-size:10px;color:${w.missed > 0 ? "var(--amber)" : "var(--emerald)"};">missed ${w.missed}/${w.attempts}</span></div>`).join("")
            : `<span class="ctx-note">No drill records yet. Run <code>/quiz &lt;topic&gt;</code> or log DSA practice below.</span>`
        }
      </div>
      <div class="insp-card">
        <span class="insp-field-label">DSA Practice Log (${dsaLogs.length})</span>
        <div class="insp-list" id="dsa-logs-list">
          ${
            dsaLogs.length
              ? dsaLogs.slice(0, 12).map((d) => `<div class="insp-item"><span class="insp-item-name" style="flex-direction:column;align-items:flex-start;gap:1px;"><span class="mono" style="font-size:9.5px;color:${d.outcome === "solved" ? "var(--emerald)" : d.outcome === "partial" ? "var(--amber)" : "var(--danger-text)"};">${escapeHtml(d.difficulty)} · ${escapeHtml(d.outcome)}</span><span style="font-size:11.5px;">${escapeHtml(d.topic)}</span></span><button type="button" class="thread-del-btn" style="opacity:0.85;" data-del-dsa="${escapeHtml(d.id)}" title="Delete log">${icon("close", 11)}</button></div>`).join("")
              : `<span class="ctx-note">Say <code>log: solved two-pointer, medium, got it</code> or add below.</span>`
          }
        </div>
        <input type="text" class="insp-input" id="dsa-topic-input" placeholder="Topic (e.g. two-pointer, graphs)" />
        <div class="code-header-actions">
          <select class="insp-select" id="dsa-diff-select" style="flex:1;">
            <option value="easy">Easy</option>
            <option value="medium" selected>Medium</option>
            <option value="hard">Hard</option>
          </select>
          <select class="insp-select" id="dsa-out-select" style="flex:1;">
            <option value="solved">Solved</option>
            <option value="partial">Partial</option>
            <option value="missed">Missed</option>
          </select>
        </div>
        <button type="button" class="btn-primary-sm" id="dsa-add-btn">Log DSA Session</button>
      </div>
      <div class="insp-card">
        <div class="insp-row">
          <span class="insp-field-label">Mock Interviews (${interviews.length})</span>
          <span class="mono" style="font-size:9.5px;color:var(--text-muted);">/interview</span>
        </div>
        <div class="insp-list">
          ${
            interviews.length
              ? interviews.slice(0, 8).map((iv) => `<div class="insp-item"><span class="insp-item-name" style="flex-direction:column;align-items:flex-start;gap:1px;"><span class="mono" style="font-size:9.5px;color:var(--accent);">${escapeHtml(iv.topic)} · ${escapeHtml(iv.difficulty)}</span><span style="font-size:11px;white-space:normal;">${escapeHtml(String(iv.question || "").slice(0, 110))}</span></span><button type="button" class="thread-del-btn" style="opacity:0.85;" data-del-iv="${escapeHtml(iv.id)}" title="Delete attempt">${icon("close", 11)}</button></div>`).join("")
              : `<span class="ctx-note">Opt-in per session via <code>/interview &lt;topic&gt; [easy|medium|hard]</code>.</span>`
          }
        </div>
      </div>
      <div class="insp-card">
        <div class="insp-row">
          <span class="insp-field-label">Learned Mode Patterns</span>
          ${usageCounts.length ? `<button type="button" class="btn-ghost" id="usage-reset-btn" style="height:22px;padding:0 8px;font-size:10px;">Reset</button>` : ""}
        </div>
        ${
          usageCounts.length
            ? usageCounts.slice(0, 6).map((c) => `<div class="insp-row"><span class="mono" style="font-size:10px;">M${c.mode_id} → ${escapeHtml(c.model)}</span><span class="mono" style="font-size:10px;color:var(--text-muted);">${c.count}×</span></div>`).join("")
            : `<span class="ctx-note">No local model-switch patterns recorded yet.</span>`
        }
        ${usageSuggestions.length ? `<div class="ctx-note" style="color:var(--accent);">${usageSuggestions.length} pending default suggestion(s) in Model Picker.</div>` : ""}
      </div>`;
    $("cal-save-btn")?.addEventListener("click", async () => {
      const path = $("cal-folder-input").value.trim();
      const { ok, data } = await fetchJson("/api/goals/calendar/folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path }),
      });
      showToast(ok ? `Watching ${path || "none"} (${(data.events || []).length} upcoming)` : data.error || "Invalid folder", ok ? "ok" : "error");
      if (ok) refreshInspectorTab();
    });
    $("cal-clear-btn")?.addEventListener("click", async () => {
      await fetchJson("/api/goals/calendar/folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: "" }),
      });
      refreshInspectorTab();
    });
    body.querySelectorAll("[data-approve-plan]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.getAttribute("data-approve-plan");
        const { ok } = await fetchJson(`/api/plans/${encodeURIComponent(pid)}/approve`, { method: "POST" });
        showToast(ok ? "Plan approved" : "Approve failed", ok ? "ok" : "error");
        if (ok) refreshInspectorTab();
      });
    });
    body.querySelectorAll("[data-edit-plan]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.getAttribute("data-edit-plan");
        const target = plans.find((x) => x.id === pid);
        const raw = prompt("Edit steps (one per line):", (target?.steps || []).map((s) => s.title).join("\n"));
        if (!raw || !raw.trim()) return;
        const steps = raw.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        const { ok } = await fetchJson(`/api/plans/${encodeURIComponent(pid)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ steps }),
        });
        showToast(ok ? "Plan updated" : "Edit failed", ok ? "ok" : "error");
        if (ok) refreshInspectorTab();
      });
    });
    body.querySelectorAll("[data-step-plan]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.getAttribute("data-step-plan");
        btn.disabled = true;
        const { ok, data } = await fetchJson(`/api/plans/${encodeURIComponent(pid)}/step`, { method: "POST" });
        showToast(ok ? `Completed step ${(data.step_index ?? 0) + 1}` : data.error || "Step paused", ok ? "ok" : "error");
        refreshInspectorTab();
      });
    });
    body.querySelectorAll("[data-cancel-plan]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.getAttribute("data-cancel-plan");
        const { ok } = await fetchJson(`/api/plans/${encodeURIComponent(pid)}/cancel`, { method: "POST" });
        if (ok) refreshInspectorTab();
      });
    });
    body.querySelectorAll("[data-del-plan]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.getAttribute("data-del-plan");
        const { ok } = await fetchJson(`/api/plans/${encodeURIComponent(pid)}`, { method: "DELETE" });
        if (ok) refreshInspectorTab();
      });
    });
    $("goals-rem-toggle")?.addEventListener("click", async () => {
      const { ok } = await fetchJson("/api/goals/reminders/toggle", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !remOn }),
      });
      showToast(ok ? `Toast reminders ${!remOn ? "enabled" : "paused"}` : "Update failed", ok ? "ok" : "error");
      if (ok) refreshInspectorTab();
    });
    $("goal-add-btn")?.addEventListener("click", async () => {
      const text = $("goal-text-input").value.trim();
      if (!text) return showToast("Enter a goal description", "error");
      const linked_project = $("goal-proj-input").value.trim() || null;
      const rawDue = $("goal-due-input").value;
      const due_at = rawDue ? new Date(rawDue).toISOString() : null;
      const { ok, data } = await fetchJson("/api/goals", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, linked_project, due_at }),
      });
      showToast(ok ? "Goal added" : data.error || "Could not add goal", ok ? "ok" : "error");
      if (ok) refreshInspectorTab();
    });
    body.querySelectorAll("[data-goal-status]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        const gid = sel.getAttribute("data-goal-status");
        const { ok } = await fetchJson(`/api/goals/${encodeURIComponent(gid)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: sel.value }),
        });
        showToast(ok ? `Goal marked ${sel.value.replace("_", " ")}` : "Update failed", ok ? "ok" : "error");
        if (ok) refreshInspectorTab();
      });
    });
    body.querySelectorAll("[data-del-goal]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const gid = btn.getAttribute("data-del-goal");
        const { ok } = await fetchJson(`/api/goals/${encodeURIComponent(gid)}`, { method: "DELETE" });
        if (ok) {
          showToast("Goal deleted", "ok");
          refreshInspectorTab();
        }
      });
    });
    $("usage-reset-btn")?.addEventListener("click", async () => {
      const { ok } = await fetchJson("/api/memory/usage-nudges/reset", { method: "POST" });
      showToast(ok ? "Usage patterns cleared" : "Reset failed", ok ? "ok" : "error");
      if (ok) refreshInspectorTab();
    });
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
    $("dsa-add-btn")?.addEventListener("click", async () => {
      const topic = $("dsa-topic-input").value.trim();
      if (!topic) return showToast("Enter a DSA topic", "error");
      const { ok, data } = await fetchJson("/api/study/dsa", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ topic, difficulty: $("dsa-diff-select").value, outcome: $("dsa-out-select").value }),
      });
      showToast(ok ? "DSA session logged" : data.error || "Failed", ok ? "ok" : "error");
      if (ok) refreshInspectorTab();
    });
    body.querySelectorAll("[data-del-dsa]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const lid = btn.getAttribute("data-del-dsa");
        const { ok } = await fetchJson(`/api/study/dsa/${encodeURIComponent(lid)}`, { method: "DELETE" });
        if (ok) {
          showToast("Log deleted", "ok");
          refreshInspectorTab();
        }
      });
    });
    body.querySelectorAll("[data-del-iv]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const iid = btn.getAttribute("data-del-iv");
        const { ok } = await fetchJson(`/api/study/interviews/${encodeURIComponent(iid)}`, { method: "DELETE" });
        if (ok) {
          showToast("Interview record deleted", "ok");
          refreshInspectorTab();
        }
      });
    });
    $("paper-sum-btn")?.addEventListener("click", async () => {
      const src = $("paper-src-input").value.trim();
      const out = $("paper-sum-out");
      if (!src) return showToast("Enter an arXiv URL/ID or local path", "error");
      if (out) out.textContent = "Summarizing paper & filing into RAG...";
      const { ok, data } = await fetchJson("/api/study/summarize-paper", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source: src }),
      });
      if (!ok) {
        if (out) out.textContent = data.error || "Summarization failed.";
        return showToast(data.error || "Paper summary failed", "error");
      }
      showToast(`Filed ${data.source_ref} (${data.stored_chunks} chunk(s))`, "ok");
      appendSystemEvent(`Paper summarized (${data.source_ref}): ${data.title}`);
      refreshInspectorTab();
    });
    $("rag-index-btn")?.addEventListener("click", async () => {
      const { ok, data } = await fetchJson("/api/memory/index", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: $("rag-path").value.trim() }),
      });
      if (!ok) return showToast(data.error || "Indexing failed", "error");
      const warn = (data.skipped || []).length ? ` (${data.skipped.length} PDF/file skipped)` : "";
      showToast(`Indexed ${data.indexed_chunks} chunks across ${data.files_indexed || 0} file(s)${warn}`, "ok");
      refreshStatus();
      refreshInspectorTab();
    });
    $("rag-reindex-all-btn")?.addEventListener("click", async () => {
      let total = 0;
      for (const folder of studyFolders) {
        const { ok, data } = await fetchJson("/api/memory/index", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: folder }),
        });
        if (ok) total += Number(data.indexed_chunks || 0);
      }
      showToast(`Re-indexed ${total} chunk(s)`, "ok");
      refreshStatus();
      refreshInspectorTab();
    });
    body.querySelectorAll("[data-del-src]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const source = btn.getAttribute("data-del-src");
        const source_type = btn.getAttribute("data-del-src-type");
        const { ok } = await fetchJson("/api/memory/study-sources", {
          method: "DELETE",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source_type, source }),
        });
        if (ok) {
          showToast(`Removed ${source}`, "ok");
          refreshStatus();
          refreshInspectorTab();
        }
      });
    });
  }

  return { openInCanvas, toggleInspector, switchInspectorTab, refreshInspectorTab };
}
