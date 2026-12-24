"""
KAKU — Local Offline Goal Reminder Scheduler & Native Windows Toast Notifier
Zero external dependencies, zero network calls.
IMPORTANT LIMIT: Reminders only fire while the KAKU bridge server process is running.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional
from xml.sax.saxutils import escape as xml_escape

logger = logging.getLogger("KakuReminders")


def send_windows_toast(title: str, body: str) -> bool:
    """
    Sends a native Windows Toast notification via built-in WinRT PowerShell APIs.
    Safe against XML/quote injection; silently returns False on non-Windows hosts.
    """
    if sys.platform != "win32":
        logger.debug("Toast skipped on non-Windows platform: %s", title)
        return False
    safe_title = xml_escape((title or "KAKU Reminder")[:80])
    safe_body = xml_escape((body or "")[:200])
    # Pass strings via environment variables to avoid any PowerShell command-line escaping/injection risk
    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null; "
        "$t = $env:KAKU_TOAST_TITLE; $b = $env:KAKU_TOAST_BODY; "
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        "$xml.LoadXml('<toast><visual><binding template=\"ToastText02\"><text id=\"1\">' + $t + '</text><text id=\"2\">' + $b + '</text></binding></visual></toast>'); "
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $xml; "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('KAKU').Show($toast);"
    )
    env = os.environ.copy()
    env["KAKU_TOAST_TITLE"] = safe_title
    env["KAKU_TOAST_BODY"] = safe_body
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
            env=env,
            capture_output=True,
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode == 0
    except Exception as exc:
        logger.debug("Windows toast notification warning: %s", exc)
        return False


class ReminderScheduler:
    """Lightweight asyncio loop firing due local goals once via Windows Toast + WebSocket."""

    def __init__(
        self,
        get_agent: Callable[[], Optional[Any]],
        manager: Any,
        *,
        poll_interval_s: float = 20.0,
        notifier: Callable[[str, str], bool] = send_windows_toast,
    ):
        self._get_agent = get_agent
        self.manager = manager
        self.poll_interval_s = max(1.0, float(poll_interval_s))
        self._notifier = notifier
        self.enabled: bool = (os.environ.get("KAKU_REMINDERS_ENABLED") or "1").strip().lower() not in (
            "0", "false", "off", "no"
        )
        self.fired_count: int = 0
        self.last_check_at: Optional[str] = None

    def set_enabled(self, flag: bool) -> bool:
        self.enabled = bool(flag)
        return self.enabled

    def status(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "poll_interval_s": self.poll_interval_s,
            "fired_count": self.fired_count,
            "last_check_at": self.last_check_at,
            "delivery_note": "Reminders fire via Windows Toast only while KAKU is running.",
        }

    async def check_once(self, now: Optional[datetime] = None) -> List[Dict[str, Optional[str]]]:
        """Checks for due unreminded goals and fires Toast + WS event once per goal."""
        if not self.enabled:
            return []
        agent = self._get_agent()
        store = getattr(agent, "goals", None) if agent else None
        if store is None:
            return []
        ref = now or datetime.now(timezone.utc)
        self.last_check_at = ref.replace(microsecond=0).isoformat()
        due_goals = store.list_due_unreminded(now=ref)
        fired: List[Dict[str, Optional[str]]] = []
        for g in due_goals:
            title = "KAKU Goal Reminder"
            proj = f" [{g['linked_project']}]" if g.get("linked_project") else ""
            body = f"{g['text']}{proj}"
            try:
                await asyncio.to_thread(self._notifier, title, body)
            except Exception as exc:
                logger.debug("Notifier error: %s", exc)
            try:
                await self.manager.broadcast_event({"event": "goal_reminder", "goal": g})
            except Exception:
                pass
            store.mark_reminded(str(g["id"]))
            self.fired_count += 1
            fired.append(g)
        return fired

    async def run_loop(self) -> None:
        while True:
            try:
                await self.check_once()
                await asyncio.sleep(self.poll_interval_s)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Reminder scheduler tick warning: %s", exc)
                await asyncio.sleep(self.poll_interval_s)
