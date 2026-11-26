#!/usr/bin/env python3
"""
KAKU — Direct Desktop App Launcher
Starts Ollama (if needed) and the KAKU Bridge Server in safe Mode 1 standby
(no mic/speaker/PC access until you choose a mode in the sidebar), then opens
KAKU Mission Control as a desktop app window.
"""

import json
import os
import subprocess
import time
import urllib.request

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHONW_EXE = os.path.join(ROOT_DIR, ".venv", "Scripts", "pythonw.exe")
PYTHON_EXE = os.path.join(ROOT_DIR, ".venv", "Scripts", "python.exe")
APP_URL = "http://127.0.0.1:8765/"


def _check_json(url: str, timeout: float = 1.2) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def main():
    create_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    py_bin = PYTHONW_EXE if os.path.isfile(PYTHONW_EXE) else PYTHON_EXE

    # 1. Ensure Ollama is running
    if _check_json("http://127.0.0.1:11434/api/tags") is None:
        ollama_exe = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")
        if os.path.isfile(ollama_exe):
            subprocess.Popen([ollama_exe, "serve"], creationflags=create_flags)

    # 2. Ensure Bridge Server is running (starts in Mode 1 Lockdown until user picks a mode in sidebar)
    health = _check_json("http://127.0.0.1:8765/health")
    if not health or health.get("status") != "online":
        env = os.environ.copy()
        env["KAKU_INITIAL_MODE"] = "1"
        subprocess.Popen(
            [py_bin, os.path.join(ROOT_DIR, "main.py"), "--mode", "server"],
            cwd=ROOT_DIR,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=create_flags | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        for _ in range(36):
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


if __name__ == "__main__":
    main()
