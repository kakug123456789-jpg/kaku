#!/usr/bin/env python3
"""
KAKU — Direct Desktop App Launcher
Starts Ollama (if needed) and the KAKU Bridge Server in safe Mode 1 standby
(no mic/speaker/PC access until you choose a mode in the sidebar), then opens
KAKU Mission Control as a desktop app window.
"""

import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHONW_EXE = os.path.join(ROOT_DIR, ".venv", "Scripts", "pythonw.exe")
PYTHON_EXE = os.path.join(ROOT_DIR, ".venv", "Scripts", "python.exe")
LOG_DIR = os.path.join(ROOT_DIR, "temp")
SERVER_LOG_PATH = os.path.join(LOG_DIR, "kaku_server.log")
APP_URL = "http://127.0.0.1:8765/"
_LAUNCH_LOCK_PORT = 18767


def _check_json(url: str, timeout: float = 1.2) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _acquire_launch_lock() -> socket.socket | None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", _LAUNCH_LOCK_PORT))
        sock.listen(1)
        return sock
    except OSError:
        sock.close()
        return None


def _disk_build_mtime() -> float:
    files = []
    for folder in (
        os.path.join(ROOT_DIR, "bridge"),
        os.path.join(ROOT_DIR, "brain", "agent"),
        os.path.join(ROOT_DIR, "brain", "tools"),
    ):
        if os.path.isdir(folder):
            for entry in os.listdir(folder):
                if entry.endswith(".py"):
                    files.append(os.path.join(folder, entry))
    files.extend([
        os.path.join(ROOT_DIR, "brain", "llm", "client.py"),
        os.path.join(ROOT_DIR, "brain", "memory", "memory_manager.py"),
        os.path.join(ROOT_DIR, "brain", "stt", "whisper_engine.py"),
        os.path.join(ROOT_DIR, "brain", "tts", "tts_engine.py"),
        os.path.join(ROOT_DIR, "brain", "modes", "mode_manager.py"),
        os.path.join(ROOT_DIR, "laptop", "audio_node.py"),
        os.path.join(ROOT_DIR, "config", "settings.py"),
    ])
    return max((os.path.getmtime(p) for p in files if os.path.isfile(p)), default=0.0)


def _stop_stale_kaku_processes():
    """Terminates stale background server/audio processes so desktop launches always run current code."""
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "cmdline"]):
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if "main.py" in cmd and ("--mode server" in cmd or "--mode laptop" in cmd):
                proc.terminate()
        time.sleep(0.6)
    except Exception:
        pass


def _rotate_log_if_large(path: str, max_bytes: int = 5 * 1024 * 1024) -> None:
    """Keeps runtime logs lean so long-term desktop use never bloats disk."""
    try:
        if os.path.isfile(path) and os.path.getsize(path) > max_bytes:
            with open(path, "rb") as f:
                f.seek(-512 * 1024, os.SEEK_END)
                tail = f.read()
            with open(path, "wb") as f:
                f.write(tail)
    except Exception:
        pass


def main():
    create_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    py_bin = PYTHONW_EXE if os.path.isfile(PYTHONW_EXE) else PYTHON_EXE
    os.makedirs(LOG_DIR, exist_ok=True)
    _rotate_log_if_large(SERVER_LOG_PATH)
    _rotate_log_if_large(os.path.join(LOG_DIR, "kaku_audio.log"))
    _rotate_log_if_large(os.path.join(LOG_DIR, "kaku_runtime.log"))
    lock_sock = _acquire_launch_lock()
    if lock_sock is None:
        # Another double-click is already starting the server; wait briefly and exit cleanly
        for _ in range(20):
            time.sleep(0.5)
            h = _check_json("http://127.0.0.1:8765/health")
            if h and h.get("status") == "online":
                break
        return

    try:
        # 1. Ensure Ollama is running and wait briefly so initial warmup succeeds
        if _check_json("http://127.0.0.1:11434/api/tags") is None:
            ollama_exe = shutil.which("ollama") or os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")
            if ollama_exe and os.path.isfile(ollama_exe):
                subprocess.Popen(
                    [ollama_exe, "serve"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=create_flags | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                )
                for _ in range(16):
                    time.sleep(0.5)
                    if _check_json("http://127.0.0.1:11434/api/tags") is not None:
                        break

        # 2. Ensure Bridge Server is online AND running latest code (recycle stale old processes automatically)
        health = _check_json("http://127.0.0.1:8765/health")
        disk_mtime = _disk_build_mtime()
        server_stale = bool(
            health
            and health.get("status") == "online"
            and float(health.get("build_mtime") or 0.0) < (disk_mtime - 0.5)
        )
        if server_stale:
            _stop_stale_kaku_processes()
            health = None

        if not health or health.get("status") != "online":
            env = os.environ.copy()
            env["KAKU_INITIAL_MODE"] = "1"
            with open(SERVER_LOG_PATH, "a", encoding="utf-8", errors="replace") as log_f:
                subprocess.Popen(
                    [py_bin, os.path.join(ROOT_DIR, "main.py"), "--mode", "server"],
                    cwd=ROOT_DIR,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_f,
                    stderr=log_f,
                    creationflags=create_flags | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                )
            for _ in range(60):
                time.sleep(0.5)
                h = _check_json("http://127.0.0.1:8765/health")
                if h and h.get("status") == "online":
                    break

        # 3. Open Mission Control desktop window (normal visible window)
        edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
        chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        if os.path.isfile(edge):
            subprocess.Popen([edge, f"--app={APP_URL}"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif os.path.isfile(chrome):
            subprocess.Popen([chrome, f"--app={APP_URL}"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            os.startfile(APP_URL)
    finally:
        lock_sock.close()


if __name__ == "__main__":
    main()
