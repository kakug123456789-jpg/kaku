#!/usr/bin/env python3
"""
KAKU — Host Environment Diagnostic Script
Checks CPU, RAM, GPU/CUDA, audio hardware, Ollama, and ADB connectivity.
"""

import os
import platform
import shutil
import subprocess
import sys
import urllib.request
import json

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

def print_header(title):
    print("\n" + "=" * 65)
    print(f"   {title}")
    print("=" * 65)

def check_python():
    print_header("1. PYTHON ENVIRONMENT")
    ver = sys.version.split()[0]
    print(f"• Python Version: {ver} ({platform.architecture()[0]})")
    print(f"• Executable:     {sys.executable}")
    if sys.version_info < (3, 10):
        print("  ⚠️  WARNING: Python 3.10+ (preferably 3.11) is recommended for KAKU.")
    else:
        print("  ✅ Python version is compatible.")

def check_hardware():
    print_header("2. HOST PC HARDWARE SPECIFICATIONS")
    print(f"• OS:             {platform.system()} {platform.release()} (Build {platform.version()})")
    print(f"• Processor:      {platform.processor() or os.environ.get('PROCESSOR_IDENTIFIER', 'Unknown')}")
    print(f"• Logical Cores:  {os.cpu_count()}")

    # RAM detection via ctypes for Windows without external pip packages
    try:
        import ctypes
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        total_gb = stat.ullTotalPhys / (1024 ** 3)
        avail_gb = stat.ullAvailPhys / (1024 ** 3)
        print(f"• Total RAM:      {total_gb:.2f} GB")
        print(f"• Available RAM:  {avail_gb:.2f} GB")
    except Exception as e:
        print(f"• RAM query:      Could not query via kernel32 ({e})")

    # GPU Check via nvidia-smi
    print("\n[GPU & CUDA Detection]")
    try:
        nvidia_out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
            stderr=subprocess.DEVNULL,
            text=True
        ).strip()
        print(f"  ✅ NVIDIA GPU Detected: {nvidia_out}")
    except Exception:
        print("  ℹ️  No NVIDIA GPU detected or nvidia-smi not in PATH. Will default to CPU/quantized GGUF.")

def check_audio():
    print_header("3. AUDIO HARDWARE (SOUNDDEVICE)")
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        default_in = sd.default.device[0]
        default_out = sd.default.device[1]
        print(f"• Default Input Device:  {devices[default_in]['name'] if default_in >= 0 else 'None'}")
        print(f"• Default Output Device: {devices[default_out]['name'] if default_out >= 0 else 'None'}")
        print(f"• Total Audio Devices:   {len(devices)}")
        print("  ✅ Audio engine (sounddevice) is operational.")
    except ImportError:
        print("  ℹ️  'sounddevice' is not yet installed in this environment. Run: pip install -r requirements.txt")
    except Exception as e:
        print(f"  ⚠️  Error querying audio devices: {e}")

def check_ollama():
    print_header("4. LOCAL LLM RUNTIME (OLLAMA) & MODEL ROLES")
    url = "http://127.0.0.1:11434/api/tags"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Kaku-Doctor"})
        with urllib.request.urlopen(req, timeout=2.5) as response:
            if response.status == 200:
                data = json.loads(response.read().decode())
                models = [m.get("name") for m in data.get("models", []) if m.get("name")]
                print("  ✅ Ollama daemon is running on http://127.0.0.1:11434")
                if not models:
                    print("  • Installed models: None (run: ollama pull llama3.2:3b)")
                    return
                try:
                    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                    if root_dir not in sys.path:
                        sys.path.insert(0, root_dir)
                    from brain.llm.catalog import MODEL_CATALOG, describe_model
                    for name in models:
                        info = describe_model(name)
                        print(f"    - {name:<24} [{info.get('size_hint', 'Local'):<6}] {info.get('role', '')}")
                    missing = [m for m in MODEL_CATALOG if m not in models]
                    if missing:
                        print(f"  ℹ️  Optional catalog models not installed: {', '.join(missing)}")
                except Exception:
                    print(f"  • Installed models: {', '.join(models)}")
    except Exception:
        print("  ❌ Ollama is NOT running or not installed.")
        print("     To install Ollama, visit: https://ollama.com/download")
        print("     After install, run: ollama pull llama3.2:3b")

def check_voice_and_desktop():
    print_header("5. SPEECH MODELS & PC LAUNCHER")
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    piper_model = os.path.join(root_dir, "models", "en_US-lessac-medium.onnx")
    whisper_dir = os.path.join(root_dir, "models", "whisper", "models--Systran--faster-whisper-small.en")
    launcher = os.path.join(root_dir, "launch_kaku.vbs")

    print(f"• Piper TTS Model:     {'✅ Ready' if os.path.isfile(piper_model) else '❌ Missing (run scripts/download_models.py)'}")
    print(f"• Whisper STT Cache:   {'✅ Ready' if os.path.isdir(whisper_dir) else '⚠️ Not pre-cached (run scripts/download_models.py)'}")
    print(f"• Desktop Launcher:    {'✅ Ready (launch_kaku.vbs)' if os.path.isfile(launcher) else '⚠️ Run scripts/create_desktop_icon.py'}")
    db_path = os.path.join(root_dir, "data", "kaku_memory.sqlite")
    if os.path.isfile(db_path):
        try:
            import sqlite3
            conn = sqlite3.connect(db_path, timeout=3.0)
            integrity = conn.execute("PRAGMA quick_check(1)").fetchone()[0]
            jmode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            vecs = conn.execute("SELECT COUNT(*) FROM semantic_memory").fetchone()[0]
            msgs = conn.execute("SELECT COUNT(*) FROM conversation_history").fetchone()[0]
            conn.close()
            print(f"• SQLite Memory DB:    {'✅' if str(integrity).lower() == 'ok' else '⚠️'} {integrity} (mode={jmode}, {msgs} msgs, {vecs} vectors)")
        except Exception as exc:
            print(f"• SQLite Memory DB:    ⚠️ Check failed ({exc})")


if __name__ == "__main__":
    print("=" * 65)
    print("       PROJECT KAKU — HOST ENVIRONMENT DIAGNOSTIC TOOL       ")
    print("=" * 65)
    check_python()
    check_hardware()
    check_audio()
    check_ollama()
    check_voice_and_desktop()
    print("\n" + "=" * 65)
    print(" Diagnostic scan complete!")
    print("=" * 65)
