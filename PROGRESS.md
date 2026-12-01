# 📊 Project KAKU — Development Progress & Session Log

> **Autonomous, Private, Jarvis-like Windows PC Assistant**  
> Architecture: 100% Local Windows PC (Laptop Mic/Speaker + FastAPI Bridge + Faster-Whisper + Ollama + Piper TTS)

---

### 🗺️ Sprint & Release Status

| Milestone | Focus Area | Status | Key Deliverables |
| :--- | :--- | :---: | :--- |
| **Day 1** | **Core Scaffolding & Diagnostics** | 🟢 **Complete** | Project layout, config system, and environment diagnostics (`scripts/check_env.py`). |
| **Day 2** | **Speech Pipeline & Bridge** | 🟢 **Complete** | Faster-Whisper STT (`base.en`), Piper TTS (`16kHz`), WebSocket VAD streaming, turn manager. |
| **Day 3** | **Wake-Word & Agent Core** | 🟢 **Complete** | Wake-word detection (`Hey Kaku`), Ollama `llama3.2:3b` cognition, Windows automation tools. |
| **Day 4** | **Mission Control Web Dashboard** | 🟢 **Complete** | Dark glassmorphism desktop UI (`http://127.0.0.1:8765/`), oscilloscope, telemetry, chat feed. |
| **Day 5** | **PC-Only Pivot & Latency Tuning** | 🟢 **Complete** | Abandoned tablet node; built native [laptop/audio_node.py](file:///d:/0_last_Sems/kaku/laptop/audio_node.py) with echo suppression, adaptive VAD, and desktop shortcut (`KAKU.lnk`). |
| **Day 6** | **Persistent Long-Term Memory** | 🟢 **Complete** | SQLite session tracking, preference & name persistence, history search, LLM `[Memory Context]` injection. |
| **Day 7** | **Full Laptop Control, 5+1 Modes & Hardening** | 🟢 **Complete** | 330+ item laptop indexer, interactive disambiguation, rate limiting, `/api/status`, and end-to-end verification (`scripts/verify_kaku.py`). |

---

## 📌 Recent Changes (PC-Only Native Architecture & Low-Latency English Pipeline)
- **Tablet Removal**: Removed obsolete `tablet/` scripts, `rescue.py`, `tablet_rescuer.ps1`, and ADB tooling; refactored `config/default_config.yaml`, `bridge/server.py`, `scripts/check_env.py`, and `web/` for 100% local PC operation.
- **Full Laptop Control & Interactive Clarification**: Added [brain/tools/laptop_indexer.py](file:///d:/0_last_Sems/kaku/brain/tools/laptop_indexer.py) + interactive multi-turn disambiguation in [brain/agent/core.py](file:///d:/0_last_Sems/kaku/brain/agent/core.py) (`open ...`, `find ...`, `close ...`, volume, media, screenshots, web/YouTube search).
- **7 Operational Modes + Study Mode**:
  - Mode 1 (Text-Only Lockdown), Mode 2 (Voice Chat), Mode 3 (App & File Operator — full read/open access to files), Mode 4 (CSE AI/ML Studio — create & edit/modify files), Mode 5 (Auto-Pilot Task Executor — completes tasks end-to-end and pauses to ask permission with reason on risky/unacceptable actions), Mode 6 (**KAKU The Knight** robotics standby), and Mode 7 (**Study Mode** — live internet research & academic tutoring).
- **Low-Latency Voice & Clean English Pipeline**: Removed continuous live screen sharing and `qwen3.5:9b` VLM overhead; standardized on Piper Neural TTS (`en_US-lessac-medium`), CUDA `base.en` STT with startup warmup, and `llama3.2:3b` (`num_ctx: 4096`) streaming chat.
