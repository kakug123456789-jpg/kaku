#!/usr/bin/env python3
"""
KAKU — Master Application Runner
Entry point for Project Kaku: Server mode (WebSocket Bridge), Interactive CLI mode, and Doctor diagnostics.
"""

import argparse
import asyncio
import os
import sys
import logging

# Ensure root workspace is in sys.path and handle pythonw.exe (where stdout/stderr are None)
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

if sys.stdout is None or sys.stderr is None:
    _log_dir = os.path.join(ROOT_DIR, "temp")
    os.makedirs(_log_dir, exist_ok=True)
    _log_file = open(os.path.join(_log_dir, "kaku_runtime.log"), "a", encoding="utf-8", errors="replace")
    if sys.stdout is None:
        sys.stdout = _log_file
    if sys.stderr is None:
        sys.stderr = _log_file

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def print_banner():
    banner = r"""
  ██╗  ██╗ █████╗ ██╗  ██╗██╗   ██╗
  ██║ ██╔╝██╔══██╗██║ ██╔╝██║   ██║
  █████╔╝ ███████║█████╔╝ ██║   ██║
  ██╔═██╗ ██╔══██║██╔═██╗ ██║   ██║
  ██║  ██╗██║  ██║██║  ██╗╚██████╔╝
  ╚═╝  ╚═╝╚═╝  ╚═╝╚═╝  ╚═╝ ╚═════╝ 
  Autonomous Private Jarvis-like Assistant
    """
    print(banner)


def run_doctor():
    """Runs host environment diagnostic checks."""
    try:
        from scripts.check_env import (
            check_python,
            check_hardware,
            check_audio,
            check_ollama,
            check_voice_and_desktop,
        )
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
    except Exception as e:
        print(f"[!] Error running diagnostics: {e}")


def run_cli_session(config_path: str):
    """Starts an interactive terminal session with Kaku Agent."""
    print_banner()
    print("[*] Initializing Kaku Agent Core...")
    try:
        from brain.agent.core import KakuAgent
        agent = KakuAgent(config_path=config_path)
        print("✅ Kaku Agent online! Type your message, or 'exit' / 'quit' to stop.")
        print("   Commands to try: 'what time is it', 'system status', 'lock my pc', or any Jarvis question.\n")
    except Exception as e:
        print(f"[!] Failed to initialize Kaku Agent: {e}")
        return

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    while True:
        try:
            user_input = input("\nYou > ").strip()
            if not user_input:
                continue
            if user_input.lower() in ("exit", "quit", "q"):
                print("Kaku: Standing by. Goodbye, sir.")
                break

            reply = loop.run_until_complete(agent.handle_user_input(user_input))
            print(f"\nKaku > {reply}")

        except (KeyboardInterrupt, EOFError):
            print("\nKaku: Session terminated.")
            break


def run_bridge_server(host: str, port: int):
    """Starts the low-latency FastAPI + WebSocket bridge server."""
    print_banner()
    print(f"[*] Starting Kaku Bridge Server on {host}:{port}...")
    import uvicorn
    uvicorn.run("bridge.server:app", host=host, port=port, reload=False)


def run_laptop_node(host: str, port: int):
    """Starts the interactive laptop microphone + speaker audio daemon."""
    print_banner()
    print(f"[*] Connecting Laptop Audio Node to {host}:{port}...")
    from laptop.audio_node import main as laptop_main
    sys.argv = [sys.argv[0], "--host", host, "--port", str(port)]
    laptop_main()


def main():
    parser = argparse.ArgumentParser(description="KAKU — Master Autonomous Assistant Runner")
    parser.add_argument(
        "--mode",
        choices=["server", "cli", "doctor", "laptop"],
        default="server",
        help="Run mode: 'server' (WebSocket bridge), 'cli' (Interactive terminal chat), 'doctor' (Hardware diagnostics), 'laptop' (Laptop mic/speaker voice node)"
    )
    parser.add_argument(
        "--config",
        type=str,
        default="config/default_config.yaml",
        help="Path to configuration YAML file"
    )
    parser.add_argument(
        "--host",
        type=str,
        default="127.0.0.1",
        help="Server host address (for --mode server / --mode laptop; defaults to localhost for privacy)"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Server port (for --mode server / --mode laptop)"
    )
    args = parser.parse_args()

    if args.mode == "doctor":
        run_doctor()
    elif args.mode == "cli":
        run_cli_session(config_path=args.config)
    elif args.mode == "laptop":
        target_host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
        run_laptop_node(host=target_host, port=args.port)
    else:
        run_bridge_server(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
