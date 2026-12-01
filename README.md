# KAKU — Autonomous, Private, Jarvis-like Windows PC Assistant

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Python: 3.11+](https://img.shields.io/badge/Python-3.11+-brightgreen.svg)](https://www.python.org/)
[![Status: Live PC Release](https://img.shields.io/badge/Status-Live_PC_Release-00f59b.svg)]()

> **"Kaku is a personal, fully private, voice-interactive AI assistant running 100% locally on your Windows PC under a zero-cloud-dependence model."**

---

## 🏛️ Architecture: Local PC Brain, Voice & System Automation

```mermaid
flowchart TD
    subgraph AUDIO ["PC Sensory & Voice I/O"]
        MIC["🎤 Laptop Microphone (16kHz PCM)"]
        SPK["🔊 Laptop Speakers"]
        DAEMON["⚡ Laptop Audio Node (laptop/audio_node.py)"]
        UI["🖥️ Mission Control Desktop App (http://127.0.0.1:8765/)"]
        MIC --> DAEMON
        DAEMON --> SPK
    end

    subgraph CORE ["Bridge & Speech Pipeline"]
        WS["FastAPI + WebSocket Server (bridge/server.py)"]
        WAKE["Wake-Word Engine ('Hey Kaku')"]
        STT["Faster-Whisper STT (base.en)"]
        TTS["Piper Neural TTS (en_US-lessac-medium)"]
    end

    subgraph COGNITION ["Reasoning, Memory & Laptop Control"]
        AGENT["KakuAgent + Interactive Disambiguation (brain/agent/core.py)"]
        LLM["Ollama Local LLM (llama3.2:3b)"]
        MEM[("SQLite Long-Term Memory")]
        IDX["Laptop App/File/Setting Indexer (330+ items)"]
        TOOLS["Volume, Media, Screenshots, Apps, Power"]
    end

    DAEMON <==>|Local WebSocket| WS
    UI <==>|HTTP + WebSocket| WS
    WS --> WAKE --> STT --> AGENT
    AGENT <==> LLM
    AGENT <==> MEM
    AGENT --> IDX --> TOOLS
    AGENT --> TTS --> WS
```

---

## 📁 Repository Structure

```text
kaku/
├── assets/
│   └── kaku_icon.ico        # Custom KAKU cyber-cyan orb desktop icon
├── brain/                   # Core AI & System Engine
│   ├── agent/core.py        # Autonomous reasoning + interactive clarification
│   ├── llm/client.py        # Ollama client with warmup & model auto-fallback
│   ├── memory/memory_manager.py # SQLite sessions, preferences, & history search
│   ├── modes/
│   │   ├── mode_manager.py      # 7 operational modes (Modes 1–6 + Study Mode)
│   │   └── robotics_suit.py     # Mode 6 KAKU The Knight telemetry standby
│   ├── stt/whisper_engine.py    # Faster-Whisper offline STT (CUDA base.en)
│   ├── tts/
│   │   └── tts_engine.py        # Piper Neural TTS (en_US-lessac-medium)
│   ├── tools/
│   │   ├── laptop_indexer.py    # StartApps, shortcuts, folders, settings & files
│   │   ├── project_studio.py    # Mode 3 read / Mode 4 create & edit / Mode 5 run guard
│   │   ├── study_research.py    # Mode 7 Study Mode live internet research engine
│   │   └── system_tools.py      # App opener, volume, media, screenshot, power
│   └── wake_word/detector.py    # Wake-word detection & prefix stripping
├── bridge/server.py         # FastAPI server & WebSocket VAD pipeline
├── config/default_config.yaml # Master PC configuration
├── laptop/audio_node.py     # Echo-suppressed laptop mic & speaker daemon
├── scripts/
│   ├── check_env.py         # Host & speech environment diagnostics
│   ├── create_desktop_icon.py # Generates Desktop KAKU.lnk + launchers
│   ├── download_models.py   # Offline Whisper & Piper model downloader
│   └── verify_kaku.py       # End-to-end integration verification suite
├── web/                     # Mission Control Web Dashboard
├── launch_kaku.bat          # One-click PC launcher
├── launch_kaku.vbs          # Silent launcher used by Desktop shortcut
├── main.py                  # Master runner (--mode server|laptop|cli|doctor)
├── PROGRESS.md
├── requirements.txt
└── README.md
```

> 📋 **Development Log:** See [PROGRESS.md](PROGRESS.md).

---

## 🚀 Quickstart (Windows PC)

### 1. Double-Click the Desktop Icon
Click **KAKU** on your Desktop (`launch_kaku.vbs`). It automatically ensures Ollama, the Bridge Server (`http://127.0.0.1:8765/`), and the Laptop Audio Node are running, then opens Mission Control as a desktop app window.

### 2. CLI / Diagnostics
- **Start Bridge Server**: `python main.py --mode server`
- **Start Laptop Voice Node**: `python main.py --mode laptop`
- **Interactive Terminal Chat**: `python main.py --mode cli`
- **Host Diagnostic Scan**: `python main.py --mode doctor`
- **End-to-End Verification**: `python scripts/verify_kaku.py`
