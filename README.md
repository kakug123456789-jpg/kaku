# KAKU CORE — Sovereign Local Cognitive Workstation

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Python: 3.11+](https://img.shields.io/badge/Python-3.11+-brightgreen.svg)](https://www.python.org/)
[![Tests: 99 Unit + 4 E2E](https://img.shields.io/badge/Tests-99%20Unit%20%2B%204%20E2E-10b981.svg)]()

> **A private, local-first, multi-model AI workstation for Windows.** Combines 4 progressive operational modes, 6 Ollama models with adaptive routing & RAM protection, gapless WASAPI voice with `"STOP STOP"` barge-in, persistent goals/reminders, study-note & PDF RAG, `/quiz` flashcards, DSA tracking, arXiv paper summarization, opt-in `deepseek-r1:8b` mock interviews, and a modular Obsidian Cockpit UI.

---

## Mode × Capability Feature Matrix

Click the top-bar model pill (or `Ctrl+K` → **Switch Model...**) to assign any installed chat model to any mode, or switch via voice/text (`"use deepseek"`, `"reset model"`).

| Capability | M1 · Lockdown | M2 · Assistant | M3 · Scholar | M4 · Builder |
| :--- | :---: | :---: | :---: | :---: |
| Default Model | `llama3.2:3b` | `llama3.2:3b` | `gemma4:e4b` (+ auto `deepseek-r1:8b`) | `qwen2.5-coder:7b` |
| Private Text Chat & SSE Streaming | ✅ | ✅ | ✅ | ✅ |
| Goals, Portfolio, `/brief`, `.ics` Read-Only Import | ✅ | ✅ | ✅ | ✅ |
| `/quiz`, `/weak-areas`, DSA Log, `/interview` | ✅ | ✅ | ✅ | ✅ |
| Gapless WASAPI Voice (STT/TTS) & `"STOP STOP"` | 🔒 | ✅ | ✅ | 🔒 (optional) |
| Opt-in Wake-Word Gate (`Ctrl+Shift+M` kill switch) | 🔒 | ✅ | ✅ | 🔒 |
| App Launcher, Media/Power & Read-Only Files | 🔒 | ✅ | ✅ | ✅ |
| Live Web/Wikipedia Research (Adaptive TTL Cache) | 🔒 | 🔒 | ✅ | 🔒 |
| arXiv / Local Paper Summarization → RAG | 🔒 | 🔒 | ✅ | ✅ |
| Study Note / Notebook / PDF RAG Indexing | 🔒 | ✅ | ✅ | ✅ |
| Multimodal Image/Audio Analysis (`gemma4:e4b`) | 🔒 | 🔒 | ✅ | 🔒 |
| Atomic File Write, Diff Preview & Scaffolding | 🔒 | 🔒 | 🔒 | ✅ |
| Resumable `plan → confirm → execute` Task Plans | 🔒 | 🔒 | 🔒 | ✅ |

---

## From-Scratch Setup (Windows)

### 1. Core Python Environment
```powershell
git clone https://github.com/<your-username>/kaku.git
cd kaku
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Install Ollama & Pull Models
Install [Ollama for Windows](https://ollama.com/download), start the service, then pull the models you want (start with `llama3.2:3b` if host RAM is tight):

```powershell
ollama pull llama3.2:3b             # 2.0 GB — Everyday & low-latency voice core
ollama pull nomic-embed-text:v1.5   # 274 MB — Always-on 768-D semantic memory & RAG
ollama pull qwen2.5-coder:7b        # 4.7 GB — Builder coding specialist
ollama pull deepseek-r1:8b          # 5.2 GB — Proofs, reasoning trace & mock interviews
ollama pull gemma4:e4b              # 6.6 GB — Multimodal study/vision/audio lab
ollama pull qwen3.5:9b              # 6.6 GB — High-capacity generalist
```

### 3. Speech Models & Diagnostics
```powershell
.\.venv\Scripts\python.exe scripts\download_models.py   # Downloads Piper TTS & Faster-Whisper cache
.\.venv\Scripts\python.exe main.py --mode doctor        # Verifies Python, RAM, GPU, audio, Ollama, SQLite
```

### 4. Optional Dependencies (Graceful Fallbacks If Omitted)

| Optional Package | Install Command | What You Get With It | What You Get Without It |
| :--- | :--- | :--- | :--- |
| **`pypdf`** | `.\.venv\Scripts\python.exe -m pip install pypdf` | Full local `.pdf` text extraction for **Study Notes & RAG** and **Paper Summarizer** (handles encrypted & corrupted PDFs gracefully) | `.md`, `.txt`, `.rst`, `.py`, `.json`, `.yaml`, `.yml`, `.ipynb` still index offline; `.pdf` files are skipped with a clear warning |
| **`openwakeword`** | `.\.venv\Scripts\python.exe -m pip install openwakeword --no-deps` + `"scikit-learn<2,>=1" "tqdm<5,>=4" "requests<3,>=2"` | Real local ONNX neural wake-word inference (opt-in, Modes 2/3 only, `Ctrl+Shift+M` kill switch) | Falls back cleanly to word-boundary phrase verification post-STT; Vitals honestly reports `phrase_fallback` |
| **`playwright`** | `.\.venv\Scripts\python.exe -m pip install playwright` + `python -m playwright install chromium` | Runs the 4 headless Chromium E2E tests in `tests/e2e_playwright.py` | All 99 stdlib unit/API/security/resilience tests still run cleanly with zero extra dependencies |

#### Wake-Word Model Files (`openWakeWord`)
- **Pretrained ONNX models** download automatically via:
  ```powershell
  .\.venv\Scripts\python.exe -c "import openwakeword.utils as u; u.download_models(model_names=['hey_jarvis'])"
  ```
  Stored in `.venv\Lib\site-packages\openwakeword\resources\models\` (`melspectrogram.onnx`, `embedding_model.onnx`, `hey_jarvis_v0.1.onnx`).
- **Custom `hey_kaku.onnx` model:** Stock `openWakeWord` does **not** ship a pretrained `hey_kaku.onnx`. Training a custom phrase requires the Linux/Colab `openwakeword` training stack (`tensorflow-cpu==2.8.1`, `onnx-tf`, `speechbrain`, negative datasets). Once trained, drop your file at:
  ```text
  models\hey_kaku.onnx
  ```
  [detector.py](file:///d:/0_last_Sems/kaku/brain/wake_word/detector.py) automatically prioritizes `models\hey_kaku.onnx` over `hey_jarvis_v0.1.onnx`.
- **False-Positive Guidance:** Stock `openWakeWord` models target `<0.5` false activations/hour in quiet rooms. Live trigger counts and threshold appear in **Inspector → Vitals**; raise `wake_word.threshold` in [default_config.yaml](file:///d:/0_last_Sems/kaku/config/default_config.yaml) (e.g. `0.5 → 0.65`) if noisy environments trigger it too often, or press **`Ctrl+Shift+M`** to kill it instantly.

---

## Launch, Shortcuts & Slash Commands

- **Desktop App:** Double-click **KAKU** (`launch_kaku.vbs`)
- **Bridge Server:** `.\.venv\Scripts\python.exe main.py --mode server`
- **Audio Node:** `.\.venv\Scripts\python.exe main.py --mode laptop`
- **CLI Chat:** `.\.venv\Scripts\python.exe main.py --mode cli`
- **Unit Tests (99):** `.\.venv\Scripts\python.exe -m unittest discover -s tests -q`
- **Playwright E2E (4):** `.\.venv\Scripts\python.exe -m unittest tests/e2e_playwright.py -v`

**Slash Commands:** `/study`, `/prove`, `/code`, `/voice`, `/lock`, `/summarize`, `/quiz <topic>`, `/weak-areas`, `/interview <topic> [easy|medium|hard]`, `/brief`, `/canvas`, `/new`, `/heal`  
**Hotkeys:** `Ctrl+K` Command Palette · `Ctrl+B` Zen Sidebar · `Ctrl+Shift+M` Wake-Word Kill Switch · `Ctrl+Shift+C` Copy Last Reply · `Alt+1..4` Modes · `Ctrl+V` Paste Screenshot · `?` Guide · `Esc` Stop/Close  
**Voice Triggers:** `"STOP STOP"` (instant TTS & generation abort) · `"brief me"` (speaks combined `/brief` output in voice modes) · `"log: solved two-pointer problem, medium, got it"`

---

## Honest Offline-First Limits
- **Goal Reminders:** Fire via an in-process `asyncio` scheduler and native Windows Toast notifications. **KAKU must be running for reminders to fire.** Overdue items appear on next launch via `/brief`.
- **Calendar & Career Data:** `.ics` import is strictly read-only from a local folder (no Google Calendar OAuth sync), and there is no live job-posting scraper.
- **No Unrecoverable Magic:** If `data/kaku_memory.sqlite` is corrupted and no backup exists in `data/backups/`, KAKU reports that automatic recovery is impossible rather than silently erasing data.

---

## Troubleshooting (Mapped to Tested Failure Modes)

| Symptom | Cause | Resolution |
| :--- | :--- | :--- |
| **"Unable to reach my local neural core"** | Ollama daemon isn't running or port `11434` is blocked | KAKU stays safely usable in Mode 1 (`Lockdown`) without crashing. Run `ollama serve` (or launch Ollama Desktop) and click **Run Self-Heal & Backup** in **Vitals**. |
| **"SQLite database is locked"** | Duplicate KAKU process holding the WAL lock | Close extra `python.exe` / `pythonw.exe` processes in Task Manager, then restart KAKU. |
| **"SQLite database appears corrupted"** | Damaged DB file or unclean power loss | Stop KAKU and copy the newest `.sqlite` file from `data/backups/` over `data/kaku_memory.sqlite`. If `data/backups/` is empty, move the damaged file aside so KAKU initializes a clean store. |
| **Low RAM warning in Model Picker / auto-downgrade** | Free host RAM below safe margin (`2.4 GB` pre-flight / `1.4 GB` hard guard) | Either click **Use `llama3.2:3b`**, close heavy host apps, or let idle-unload (`llm.idle_unload_minutes: 15`) evict unused `gemma4`/`deepseek-r1`/`qwen3.5` models automatically. |
| **`CPU fallback (no GPU)` in Vitals** | No NVIDIA CUDA GPU or missing driver | KAKU continues running STT/LLM on CPU automatically with higher latency. Verify drivers with `nvidia-smi` and `main.py --mode doctor`. |
| **PDF skipped during Study indexing** | Missing `pypdf`, password-protected PDF, scanned image-only PDF, or corrupted file | Run `pip install pypdf` if missing; unlock encrypted copies locally before indexing; scanned PDFs need OCR first. |
| **Disk-full (`ENOSPC`) write error** | Drive containing `data/` or `projects/` is full | Atomic temp-file writes and SQLite transactions roll back without corrupting existing files/goals. Free disk space and retry. |
| **Wake-word triggers unexpectedly** | Threshold too low for room noise | Open **Inspector → Vitals** to inspect trigger count, press **`Ctrl+Shift+M`** to disable instantly, or raise `wake_word.threshold` in `config/default_config.yaml`. |

---

## Repository Structure

```text
kaku/
├── brain/              # agent/, llm/, memory/ (goals, practice, calendar_ics, study_ingest, date_parse), modes/, stt/, tts/, tools/ (incl. paper_summary), wake_word/
├── bridge/             # server.py, routes_{sessions,studio,memory,goals,plans,study}.py, audio_pipeline.py, reminders.py, media.py, vitals.py, state.py
├── config/             # default_config.yaml, settings.py (Pydantic v2)
├── laptop/             # audio_node.py (gapless WASAPI mic/speaker daemon)
├── scripts/            # check_env.py (doctor), open_kaku_app.py, create_desktop_icon.py, download_models.py, verify_kaku.py
├── tests/              # 99 unit/API/security/resilience tests + e2e_playwright.py (4 real browser tests)
├── web/                # index.html, css/{tokens,layout,components,markdown}.css, js/{app,inspector,model_picker,threads,markdown,icons}.js
├── CHANGELOG.md        # Grouped release & engineering history
├── main.py             # CLI runner (--mode server|laptop|cli|doctor)
└── requirements.txt    # Core dependencies (+ commented optional packages)
```
