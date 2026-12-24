# Project KAKU — Development Progress & Session Log

> **Autonomous, Private, Jarvis-like Windows PC Workstation**  
> Architecture: 100% Local Windows PC (Laptop Mic/Speaker + Modular FastAPI Bridge + Faster-Whisper + Ollama + Piper TTS)

---

### Sprint & Release Status

| Milestone | Focus Area | Status | Key Deliverables |
| :--- | :--- | :---: | :--- |
| **Day 1** | **Core Scaffolding & Diagnostics** | Complete | Project layout, config system, and environment diagnostics (`scripts/check_env.py`). |
| **Day 2** | **Speech Pipeline & Bridge** | Complete | Faster-Whisper STT, Piper TTS (`16kHz`), WebSocket VAD streaming, turn manager. |
| **Day 3** | **Wake-Word & Agent Core** | Complete | Wake-word detection (`Hey Kaku`), Ollama `llama3.2:3b` cognition, Windows automation tools. |
| **Day 4** | **Mission Control Web Dashboard** | Complete | Desktop UI (`http://127.0.0.1:8765/`), waveform telemetry, and chat feed. |
| **Day 5** | **PC-Only Pivot & Latency Tuning** | Complete | Native [laptop/audio_node.py](file:///d:/0_last_Sems/kaku/laptop/audio_node.py) with echo suppression, adaptive VAD, and desktop shortcut (`KAKU.lnk`). |
| **Day 6** | **Persistent Long-Term Memory** | Complete | SQLite session tracking, preference & name persistence, history search, LLM `[Memory Context]` injection. |
| **Day 7** | **Full Laptop Control, 9 Modes & Hardening** | Complete | 330+ item laptop indexer, interactive disambiguation, rate limiting, `/api/status`, and end-to-end verification (`scripts/verify_kaku.py`). |
| **v2.0** | **Foundational Modularization & Design Rebuild** | Complete | Typed Pydantic v2 config (`config/settings.py`), decomposed `brain/agent/` and `bridge/` layers, rebuilt Obsidian Mission Control UI (`web/css/`, `web/js/`), and stdlib `unittest` suite (`tests/`). |

---

## v2.0 Foundational & Design Architecture
- **Typed Packaging & Config**: Added `pyproject.toml`, trimmed unused dependencies from `requirements.txt`, and wired Pydantic v2 `config/settings.py` into `KakuAgent`.
- **Modular Backend Decomposition**:
  - `brain/agent/` split into `prompts.py` (mode directives, multimodal prompt, text hygiene), `actions.py` (safety-gated tool router & clarifications), and lean `core.py`.
  - `bridge/` split into `state.py` (`ConnectionManager`, `SlidingWindowRateLimiter`, `BridgeMetrics`, directory build-mtime tracker), `media.py` (FFmpeg audio transcoding & workspace vector indexing), `audio_pipeline.py` (pre-roll VAD & instant `STOP STOP` barge-in), and lean `server.py`.
  - `scripts/open_kaku_app.py` updated to track mtimes across `bridge/` and `brain/agent/` for automatic stale-server recycling.
- **High-Craft Obsidian Mission Control UI (`web/`)**:
  - Replaced legacy neon-cyan emoji UI (`web/style.css`, `web/app.js`) with a cohesive hairline-border obsidian design system (`web/css/design-system.css`).
  - Added monoline SVG icon library (`web/js/icons.js`), XSS-safe Markdown & code-block renderer with Copy button (`web/js/markdown.js`), grouped 9-mode command rail, compact capability-pill top bar, editorial centered feed (`max-width: 780px`), dynamic starter cards, right slide-over Inspector drawer (`Apps`, `Files`, `Scaffold`, `Memory`), `Ctrl+K` Command Palette, and tactile Crimson Stop control.
- **Automated Test Suite (`tests/`)**:
  - Fast stdlib `unittest` coverage across `test_settings.py`, `test_modes.py`, `test_safety.py`, and `test_api.py` (17 tests verifying config validation, capability gates, `STOP STOP` parsing, study research guard, `ProjectStudio` path/cmd safety, and FastAPI routes).

## Preserved Runtime Capabilities
- **4 Progressive Modes across 6 Ollama Models**: Consolidated cleanly into 4 non-overlapping tiers: `M1` **Lockdown** (`llama3.2:3b` silent private chat), `M2` **Assistant** (`llama3.2:3b` voice + apps + read-only files), `M3` **Scholar** (`gemma4:e4b` study web research + image/audio vision + **auto `deepseek-r1:8b`** proofs & collapsible reasoning trace), and `M4` **Builder** (`qwen2.5-coder:7b` code studio + file edits + Canvas + safety-gated autopilot), with `nomic-embed-text:v1.5` background `768-dim` RAG and `qwen3.5:9b` optional fallback.
- **Frontier Assistant Capabilities (v2.1)**: True token-by-token SSE streaming (`/api/chat/stream` + `AbortController` Stop), persistent multi-thread history sidebar (`New Chat`, switch, rename, delete, Markdown export), **Live Canvas Artifacts** drawer (editable source + sandboxed HTML/SVG live preview + download), universal composer document attachments, message actions (`Copy`, `Speak`, `Retry`, `Edit & Resend`), gapless WASAPI audio output (`[0.0, 0.0] ms` inter-sentence gaps), and decoupled async TTS pipelining.
- **Speech Accuracy & Instant `STOP STOP` Barge-In**: Faster-Whisper `small.en` (`int8_float16` CUDA, `beam_size=2`, `192ms` pre-roll VAD) paired with 30ms slice-interruptible Piper TTS playback and epoch-guarded cancellation across both voice and REST paths.
- **Study Mode Low Latency**: `300s` TTL cache, parallel Wikipedia fetches, intent-aware `should_auto_research()` guard.
