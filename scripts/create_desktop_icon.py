#!/usr/bin/env python3
"""
KAKU — Desktop Icon & Laptop One-Click Launcher Generator
1. Generates a crisp multi-resolution cyber-cyan Jarvis orb icon (assets/kaku_icon.ico).
2. Writes launch_kaku.bat & launch_kaku.vbs in the project root.
3. Creates a Windows Desktop shortcut (KAKU.lnk) pointing to the launcher with the custom icon.
"""

import math
import os
import struct
import subprocess
import sys
import zlib

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DIR = os.path.join(ROOT_DIR, "assets")
ICON_PATH = os.path.join(ASSETS_DIR, "kaku_icon.ico")
BAT_PATH = os.path.join(ROOT_DIR, "launch_kaku.bat")
VBS_PATH = os.path.join(ROOT_DIR, "launch_kaku.vbs")


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _render_orb_png(size: int) -> bytes:
    """Renders a transparent cyber-dark Jarvis orb with cyan glow rings and 'K' emblem as PNG bytes."""
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    radius = size * 0.46

    rows = bytearray()
    for y in range(size):
        rows.append(0)  # PNG filter type 0
        for x in range(size):
            dx = x - cx
            dy = y - cy
            dist = math.hypot(dx, dy)
            nd = dist / radius  # normalized radial distance (1.0 = outer edge)

            if nd > 1.04:
                rows.extend((0, 0, 0, 0))
                continue

            # Anti-aliased outer edge alpha
            edge_alpha = 1.0 if nd <= 0.96 else max(0.0, (1.04 - nd) / 0.08)

            # Deep obsidian background with radial cyan glow
            r, g, b = 10.0, 14.0, 24.0

            # Subtle inner blue-purple aura
            aura = math.exp(-((nd - 0.45) ** 2) / 0.14)
            r += 12 * aura
            g += 130 * aura
            b += 210 * aura

            # Bright outer neon cyan ring around nd ~ 0.84
            ring = math.exp(-((nd - 0.84) ** 2) / 0.0045)
            r += 10 * ring
            g += 215 * ring
            b += 255 * ring

            # Secondary inner segmented ring around nd ~ 0.60
            angle = math.atan2(dy, dx)
            arc_mask = 1.0 if math.sin(angle * 3.0) > -0.35 else 0.2
            inner_ring = math.exp(-((nd - 0.60) ** 2) / 0.0028) * arc_mask
            r += 35 * inner_ring
            g += 200 * inner_ring
            b += 245 * inner_ring

            # Glowing white-cyan core at center
            core = math.exp(-(nd ** 2) / 0.055)
            r += 210 * core
            g += 245 * core
            b += 255 * core

            ri = max(0, min(255, int(r)))
            gi = max(0, min(255, int(g)))
            bi = max(0, min(255, int(b)))
            ai = max(0, min(255, int(255 * edge_alpha)))
            rows.extend((ri, gi, bi, ai))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def generate_ico(output_path: str):
    """Writes a multi-resolution Windows .ico file using PNG-encoded frames."""
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    sizes = [256, 64, 48, 32, 16]
    pngs = [_render_orb_png(s) for s in sizes]

    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = bytearray()
    for sz, png_bytes in zip(sizes, pngs):
        w_byte = 0 if sz >= 256 else sz
        h_byte = 0 if sz >= 256 else sz
        entries.extend(struct.pack("<BBBBHHII", w_byte, h_byte, 0, 0, 1, 32, len(png_bytes), offset))
        offset += len(png_bytes)

    with open(output_path, "wb") as f:
        f.write(header)
        f.write(entries)
        for png_bytes in pngs:
            f.write(png_bytes)
    print(f"[OK] Generated icon: {output_path}")


def write_launchers():
    """Creates launch_kaku.bat and silent launch_kaku.vbs opening Mission Control directly."""
    bat_content = rf"""@echo off
title KAKU AI Assistant
cd /d "{ROOT_DIR}"
start "" "{ROOT_DIR}\.venv\Scripts\pythonw.exe" "{ROOT_DIR}\scripts\open_kaku_app.py"
"""
    with open(BAT_PATH, "w", encoding="utf-8") as f:
        f.write(bat_content)
    print(f"[OK] Created launcher batch: {BAT_PATH}")

    vbs_content = f'''Set WshShell = CreateObject("WScript.Shell")
WshShell.Run """{ROOT_DIR}\\.venv\\Scripts\\pythonw.exe"" ""{ROOT_DIR}\\scripts\\open_kaku_app.py""", 0, False
'''
    with open(VBS_PATH, "w", encoding="utf-8") as f:
        f.write(vbs_content)
    print(f"[OK] Created silent VBS wrapper: {VBS_PATH}")


def create_desktop_shortcut():
    """Creates Desktop\\KAKU.lnk pointing directly to pythonw.exe open_kaku_app.py with custom icon."""
    pythonw = os.path.join(ROOT_DIR, ".venv", "Scripts", "pythonw.exe")
    launcher_py = os.path.join(ROOT_DIR, "scripts", "open_kaku_app.py")
    ps_script = f"""
$desktop = [Environment]::GetFolderPath('Desktop')
if (-not $desktop) {{ $desktop = Join-Path $env:USERPROFILE 'Desktop' }}
$lnkPath = Join-Path $desktop 'KAKU.lnk'
$ws = New-Object -ComObject WScript.Shell
$sc = $ws.CreateShortcut($lnkPath)
$sc.TargetPath = '{pythonw}'
$sc.Arguments = '"{launcher_py}"'
$sc.WorkingDirectory = '{ROOT_DIR}'
$sc.IconLocation = '{ICON_PATH},0'
$sc.Description = 'KAKU — Private Interactive AI Assistant'
$sc.Save()
Write-Output $lnkPath
"""
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", ps_script],
        text=True,
        stderr=subprocess.STDOUT,
    ).strip()
    print(f"[OK] Desktop shortcut created: {out}")


if __name__ == "__main__":
    generate_ico(ICON_PATH)
    write_launchers()
    if "--no-shortcut" not in sys.argv:
        create_desktop_shortcut()
