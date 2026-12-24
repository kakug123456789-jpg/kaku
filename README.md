# KAKU CORE — Sovereign Local Cognitive Workstation (v2.2)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Python: 3.11+](https://img.shields.io/badge/Python-3.11+-brightgreen.svg)](https://www.python.org/)
[![Status: v2.2 High-Tech Cockpit](https://img.shields.io/badge/Status-v2.2_Cockpit-38bdf8.svg)]()

> **A private, low-latency, voice-interactive AI workstation running 100% locally on Windows—combining multi-model Ollama routing with per-mode model customization, gapless WASAPI speech, live research, semantic memory, atomic file editing, and a high-tech Obsidian Mission Control UI.**

---

## 4 Progressive Operational Modes (Customizable Per Mode)

Click the **active model pill** in the top bar (or press `Ctrl+K` → **Switch Model...**) to assign **any installed local model** to any mode and view its **abilities** and **how it helps you**. You can also switch hands-free in chat or voice (`"use deepseek"`, `"switch model to qwen coder"`, `"reset model"`).

| Mode | Role | Default Engine(s) | Capabilities |
| :--- | :--- | :--- | :--- |
| **M1** | **Lockdown** — Silent Private Chat | `llama3.2:3b` | Zero-peripheral text chat (mic, speaker, files, apps, web locked) |
| **M2** | **Assistant** — Voice & Workstation | `llama3.2:3b` | + Gapless WASAPI English voice (`STOP STOP`), app launch, media/power, read-only files |
| **M3** | **Scholar** — Study, Vision & Reasoning | `gemma4:e4b` + auto `deepseek-r1:8b` | + Live web/Wikipedia research (TTL cache), image/audio vision, semantic RAG, auto Reasoning Trace |
| **M4** | **Builder** — Code Studio & Auto-Pilot | `qwen2.5-coder:7b` | + Project scaffolding, atomic file read/write editing, Canvas live previews, safety-gated multi-step execution |
| **BG** | **Semantic Memory & Note RAG** | `nomic-embed-text:v1.5` | Always-on `768-dim` vector recall across chats & indexed workspace notes |

### Installed Model Strengths
- **`llama3.2:3b`** (`2.0 GB`): Ultra-fast everyday chat, summaries, and low-latency voice commands.
- **`gemma4:e4b`** (`6.6 GB`): Multimodal vision/audio analysis and grounded study synthesis.
- **`deepseek-r1:8b`** (`5.2 GB`): Deliberate chain-of-thought math, proofs, complexity, and logic with collapsible Reasoning Trace.
- **`qwen2.5-coder:7b`** (`4.7 GB`): Production code generation, debugging, refactoring, and project scaffolding.
- **`qwen3.5:9b`** (`6.6 GB`): Largest local generalist for depth, writing, and long-form planning.
- **`nomic-embed-text:v1.5`** (`274 MB`): Background semantic vector memory (not a chat model).

---

## Key Capabilities (v2.2)
- **Frontier UX**: Token-by-token SSE streaming (`/api/chat/stream`), **Response Style** selector (`Balanced` · `Concise` · `Tutor` · `Senior Eng` · `Exam Prep`), inline **`/` slash commands** (`/study`, `/prove`, `/code`, `/voice`, `/lock`, `/summarize`, `/quiz`, `/canvas`, `/new`, `/heal`), contextual follow-up chips, rich Markdown (**headings, blockquotes, comparison tables, code Copy/Canvas**), collapsible sidebar (`Ctrl+B`), full-window drag & drop, clipboard screenshot paste (`Ctrl+V`), pinned & searchable threads, and **Saved Memories** manager (`"remember that ..."`).
- **Live Canvas Artifacts**: Editable source + sandboxed HTML/SVG live preview + Copy / Save / Clear.
- **Voice & Instant Barge-In**: Faster-Whisper `small.en` (CUDA `int8_float16`), gapless WASAPI Piper TTS (`en_US-lessac-medium`), odd-byte PCM safety, and instant `STOP STOP` interruption (`<30ms` hardware abort).
- **Strength & Homeostasis**: `GET /api/vitals` (0–100 health score across Brain, GPU VRAM, Ears/Watchdog, Voice, SQLite WAL, Host Resources), `POST /api/vitals/heal` (rolling online SQLite backup + recovery), LLM circuit breaker, atomic `fsync` file writes, symlink/credential path guards, regex command safety, Auto-Pilot exception shield + loop breaker, pooled keep-alive HTTP clients, BLAS-vectorized semantic search, and localhost-only defaults.

---

## Repository Structure

```text
kaku/
├── brain/
│   ├── agent/          # core.py, actions.py, prompts.py
│   ├── llm/            # client.py (pooled router), catalog.py (model descriptions)
│   ├── memory/         # memory_manager.py (SQLite WAL, BLAS vectors, facts, threads)
│   ├── modes/          # mode_manager.py (4-mode matrix + persisted model overrides)
│   ├── stt/            # whisper_engine.py (CUDA Faster-Whisper + STOP STOP)
│   ├── tts/            # tts_engine.py (thread-safe Piper TTS + SAPI fallback)
│   ├── tools/          # laptop_indexer.py, project_studio.py, study_research.py, system_tools.py
│   └── wake_word/      # detector.py (word-boundary trigger matcher)
├── bridge/             # server.py, audio_pipeline.py, state.py, media.py, vitals.py
├── config/             # default_config.yaml, settings.py (Pydantic v2)
├── laptop/             # audio_node.py (gapless WASAPI mic/speaker daemon)
├── scripts/            # check_env.py, open_kaku_app.py, create_desktop_icon.py, download_models.py, verify_kaku.py
├── tests/              # Stdlib unittest suite (API, memory, modes, safety, settings, vitals)
├── web/                # Obsidian Cockpit v2.2 (index.html, css/design-system.css, js/{app,icons,markdown}.js)
├── main.py             # CLI runner (--mode server|laptop|cli|doctor; localhost default)
└── pyproject.toml      # v2.2.0 metadata & lint/test configuration
```

---

## Offline Reminders Limitation
Goal reminders use a local `asyncio` scheduler and native Windows Toast notifications (zero cloud push or hidden OS background service). **KAKU must be running for reminders to fire.** Missed/overdue reminders surface in the `/brief` session-start briefing the next time you open KAKU.

## Quickstart & Verification (Windows)
- **Desktop Launch**: Double-click **KAKU** on your Desktop (`launch_kaku.vbs`). Auto-starts Ollama if needed and recycles stale server builds automatically.
- **Bridge Server**: `python main.py --mode server`
- **Audio Node**: `python main.py --mode laptop`
- **Terminal Chat**: `python main.py --mode cli`
- **Diagnostics**: `python main.py --mode doctor` (hardware, GPU, audio, Ollama model roles, SQLite WAL check)
- **Unit Tests**: `python -m unittest discover -s tests -v`
- **Live E2E Verification**: `python scripts/verify_kaku.py`
