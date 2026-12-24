# Changelog — Project KAKU

All notable changes to **Project KAKU** organized by engineering round and theme (derived from the git history on `main`).

---

## Round 5 — Trustworthiness, Optional Dependencies, RAM Hardening & Docs
*Goal: close every honestly-flagged gap, protect against recurring low-RAM pressure, verify real failure modes, and make setup reproducible.*

- **PDF Study Ingestion (`fbaa691`):** Installed `pypdf` cleanly with explicit handling for password-protected PDFs (clear unlock message), corrupted PDFs, and an intact `ImportError` fallback. Added real sample, encrypted, and corrupted PDF tests.
- **Real `openWakeWord` ONNX Runtime (`b7ce529`):** Installed Windows-compatible `openwakeword 0.6.0` + official ONNX models (`hey_jarvis_v0.1.onnx` stock fallback with automatic priority for custom `models/hey_kaku.onnx`), kept opt-in default & `Ctrl+Shift+M` kill switch, and added live false-positive/trigger guidance in Vitals.
- **Playwright End-to-End Suite (`b12f8b5`):** Replaced opt-in stubs with 4 live headless Chromium tests covering Model Picker/Guide/Canvas/Files, Memory tab CRUD & rollups, Vitals controls + wake-word status, and `/quiz` + `/interview` slash commands (using CSP-safe waits).
- **Proactive Heavy-Model Idle Unload (`2029211`):** Added configurable `llm.idle_unload_minutes: 15` background loop to evict idle `gemma4`, `deepseek-r1`, and `qwen3.5` models from VRAM/RAM before pressure spikes, with last-used & unload stats in Vitals.
- **Pre-Flight RAM Check (`f4673b8`):** Added `preflight_ram_check()` before loading models heavier than `llama3.2:3b`, surfacing specific free/margin GB numbers in the Model Picker with **Use `llama3.2:3b`** or **Proceed Anyway** confirmation.
- **First-Class Failure-Mode Hardening (`ee0ab8d`):** Added explicit behavior & tests for Ollama offline (Mode 1 boot), SQLite locked/corrupted recovery hints pointing to `data/backups/` (honestly warning when no backup exists), `ENOSPC` across goals/plans/study-ingest writes, and visible CPU fallback notes in Vitals when no GPU is detected.
- **Documentation (`README.md`):** Overhauled with a Mode × Capability matrix, from-scratch Windows setup, optional dependency fallback table, `openWakeWord`/`hey_kaku.onnx` guide, and failure-mode troubleshooting table.

---

## Round 4 — Student & AI/ML Engineer Career Suite
*Goal: tailor KAKU for a 3rd-year AI/ML B.Tech student transitioning into AI/ML engineering without adding cloud dependencies.*

- **Local Read-Only `.ics` Calendar (`16842fd`):** Pure-stdlib RFC 5545 `VEVENT` parser feeding upcoming events into `/brief` and a read-only **Calendar** card inside **Inspector → Memory**.
- **Study Note & PDF RAG Ingestion (`3b27b50`):** Added `study_ingest.py` (`.md`, `.txt`, `.rst`, `.py`, `.json`, `.yaml`, `.yml`, `.ipynb`, `.pdf`) plus `GET/DELETE /api/memory/study-sources` with Re-index, Remove, and `_vec_cache` invalidation.
- **`/quiz` Flashcards & Weak Areas (`33a7caa`):** Upgraded `/quiz <topic>` to generate RAG-grounded active-recall cards and track self-reported `Got it` / `Missed` outcomes in SQLite `quiz_attempts` (ordered by miss rate, no gamified scores).
- **DSA Practice Tracker (`2bedbef`):** Added SQLite `dsa_logs`, explicit natural-language `"log: solved ..."` command, Inspector CRUD panel, and unified `/weak-areas` merging `quiz` and `dsa` topics.
- **Linked-Project Portfolio Rollup (`1f1af01`):** Rolled `goals.linked_project` into **Projects Portfolio** cards showing done/open counts, last activity date, and next open items.
- **arXiv & Local Paper Summarizer (`5b8b0a9`):** Added SSRF-safe HTTPS `export.arxiv.org` & safe-path local file summarization (**Problem / Method / Result / Relevance to you**) filed directly into RAG as `source_type="paper"`.
- **Opt-In Mock Interview Mode (`f465684`):** Added `/interview <topic> [easy|medium|hard]` using `deepseek-r1:8b` with repeat avoidance via SQLite `interview_history` and Inspector review/delete controls.
- **Opt-In Wake-Word Guard (`fb564f0`):** Defaulted `WakeWordDetector` to `enabled=False`, added `/api/vitals/wake-word` status/toggle (Modes 2/3 only), Vitals UI indicator, and global `Ctrl+Shift+M` kill switch.
- **Shared Voice `"brief me"` (`aa25900`):** Extracted `build_combined_briefing()` so `GET /api/goals/brief`, text `/brief`, and voice `"brief me"` (Piper TTS) return identical output while preserving Mode 1's speaker gate.

---

## Round 3.5 — Persistent Goals, Reminders, Planner & Action Chains
*Goal: evolve from chat interface with tools into a local assistant that tracks intent across sessions.*

- **Persistent Goals Store (`05b704c`, `f75b820`):** Added SQLite `goals` table, REST router, explicit confirm-before-save prompt (`Add '...' as a goal? y/n`), and Inspector → Memory Goals panel with inline status/delete.
- **Session-Start & `/brief` Briefing (`828c55d`):** Concise overdue, due-soon (`48h`), and stale (`>7d`) summary surfaced only on fresh sessions or explicit `/brief`.
- **Offline Toast Reminders (`2bb8119`):** Added in-process `asyncio` scheduler firing native Windows WinRT Toasts while KAKU is running (clearly documented limit).
- **NL Due-Date Parser (`5ef0218`):** Zero-dependency natural-language date/time parser that asks for clarification on ambiguous or past times rather than guessing.
- **Resumable Builder Task Plans (`60a5af6`):** Mode 4 multi-step requests propose an editable numbered plan, wait for approval, and execute/resume one step at a time with SQLite persistence.
- **Action Chains & Goal Nudges (`44f909d`, `e2d22e4`):** Permission-gated sequential action chains in `actions.py`, plus contextual open-goal nudges reusing the `.mp-nudge` banner and dismissal persistence.

---

## Round 3 — Obsidian Cockpit Visual & UX Design Pass
*Goal: cohesive design system, WCAG contrast, motion accessibility, empty states, smoothness, and responsive layout.*

- **Design Tokens & Contrast (`e4fda7c`):** Added explicit type, spacing, and motion scales in `tokens.css`; lifted `--text-muted` to `#808ea3` (WCAG AA `5.19×–5.92×`).
- **Interactive States (`be91c8e`):** Unified `:active`, `:focus-visible`, `:focus-within`, and `:disabled` styling across controls.
- **Motion Accessibility (`5407cf6`):** Added `@media (prefers-reduced-motion: reduce)` fallbacks across animations and transitions.
- **Empty States (`557be31`):** Deliberate on-brand `.empty-panel` states for Canvas, Files, Threads, and Memory.
- **Streaming & Tab Smoothness (`c3c0454`):** Coalesced SSE token paints via `requestAnimationFrame`, stabilized scrollbars (`scrollbar-gutter: stable`), and guarded async Inspector swaps with `_tabReqSeq`.
- **Responsive Layout & Nudge Polish (`8b86bf3`, `977d3fb`):** Responsive breakpoints down to compact laptops & Zen mode (`Ctrl+B`), container-scoped Model Picker, and unified `.mp-nudge` entrance animation.

---

## Round 2 — Modular Refactors & Adaptive Intelligence
*Goal: break up large monoliths and make KAKU measurably smarter while staying user-overridable and inspectable.*

- **Modular Splits (`74c7b79`, `91b5f94`, `6531b51`):** Split `design-system.css` into 4 layers (`tokens`, `layout`, `components`, `markdown`), `app.js` into ES modules (`inspector`, `model_picker`, `threads`, slim `app`), and `server.py` into FastAPI routers (`sessions`, `studio`, `memory`).
- **Adaptive Complexity Routing (`1b56cf1`):** Heuristic prompt-complexity classifier routing trivial prompts to `llama3.2:3b` and escalating hard prompts to `deepseek-r1:8b` / `qwen3.5:9b` (toggleable in Vitals).
- **Adaptive VAD Threshold (`628cc44`):** Replaced fixed `95.0` mic threshold with startup ambient calibration + EMA floor and Vitals manual override/Auto.
- **Hybrid RAG Reranking (`0b29931`):** Tunable cosine + recency decay + keyword overlap weights exposed in `config/default_config.yaml`.
- **Adaptive Scholar Cache TTL (`a04bb5b`):** Dynamic TTL tiers (`60s`/`300s`/`1800s`) based on query time-sensitivity, with Vitals override.
- **Usage-Pattern Learning (`86bddb9`):** Local SQLite `mode_usage_events` tracking and one-time dismissible default-model nudges (never auto-applied).

---

## Round 1 — Baseline Hardening & Foundation Cleanup
*Goal: clean snapshot, reliability shielding, cache/polling performance, and expanded Windows security guards.*

- **v2.2.0 Clean Baseline (`cff5b06`):** Removed retired robotics (`robotics_suit.py`), legacy UI assets, and monthly reminder workflow; locked 4-mode architecture.
- **Diff Preview & E2E Scaffold (`f9b958a`):** Added git-aware diff view inside **Inspector → Files** before Builder saves and initial Playwright scaffold.
- **Reliability & RAM Guard (`690a277`):** Stream circuit breaker, active RAM-pressure model downgrade, and failure-mode tests.
- **Performance (`0c44be9`):** Incremental vector cache updates (`memory_manager.py`) and WS-aware adaptive status polling.
- **Security Guards (`d502207`):** Expanded Windows LOLBin (`mshta`, `wmic`, `certreq`, etc.) and credential/symlink path blocking; aligned v2.2 docstrings.

---

## Earlier Releases
- **Legacy v2.0→v2.1 (`1c282a3`, `c10be2d`, `0153a69`):** Initial Windows PC assistant release; subsequent removal of live screen sharing and voice cloning, addition of Study Mode, latency optimizations, and English-only conversation focus.
