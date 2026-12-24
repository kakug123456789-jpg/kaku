"""
KAKU Bridge — Media Normalization & Workspace Semantic Note Indexing
Isolates FFmpeg audio transcoding and workspace vector indexing helpers from HTTP routes.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import shutil
import subprocess
import tempfile
from typing import Any, Optional

from brain.tools.project_studio import PROJECTS_ROOT

logger = logging.getLogger("KakuBridge")

_ALLOWED_NOTE_EXTS = {".md", ".txt", ".py", ".json", ".yaml", ".yml"}
_SKIP_DIRS = {".venv", "venv", ".git", "__pycache__", "node_modules", "models", "temp", "backups"}
_MAX_INDEX_FILES = 35
_MAX_NOTE_BYTES = 1024 * 1024
_FALLBACK_FFMPEG = r"D:\ffmpeg-7.1.1-essentials_build\ffmpeg-7.1.1-essentials_build\bin\ffmpeg.exe"


def find_ffmpeg_binary() -> Optional[str]:
    """Locates ffmpeg on PATH or falls back to the known local workstation install."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    return _FALLBACK_FFMPEG if os.path.isfile(_FALLBACK_FFMPEG) else None


def normalize_audio_to_wav_b64(raw_bytes: bytes, ext: str) -> str:
    """Ensures uploaded audio bytes are encoded as 16 kHz mono PCM WAV base64."""
    clean_ext = ext.lower().lstrip(".")
    if clean_ext == "wav" and raw_bytes[:4] == b"RIFF":
        return base64.b64encode(raw_bytes).decode("ascii")

    ffmpeg_bin = find_ffmpeg_binary()
    if not ffmpeg_bin:
        raise RuntimeError(
            "FFmpeg is required to decode non-WAV audio uploads. Please upload a .wav file or install FFmpeg."
        )

    with tempfile.TemporaryDirectory() as tmpdir:
        in_path = os.path.join(tmpdir, f"input.{clean_ext or 'bin'}")
        out_path = os.path.join(tmpdir, "output.wav")
        with open(in_path, "wb") as f:
            f.write(raw_bytes)
        res = subprocess.run(
            [ffmpeg_bin, "-y", "-i", in_path, "-ac", "1", "-ar", "16000", "-f", "wav", out_path],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=25,
        )
        if res.returncode != 0 or not os.path.isfile(out_path):
            raise RuntimeError("FFmpeg could not convert the supplied audio file into WAV format.")
        with open(out_path, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")


async def index_workspace_notes(agent: Any, raw_path: str = "") -> tuple[int, bool, str]:
    """
    Indexes local workspace files into SQLite semantic vector memory via nomic-embed-text.
    Returns (status_code, ok, payload_or_error).
    """
    target = agent.studio.resolve_path(raw_path) if raw_path.strip() else PROJECTS_ROOT
    if not agent.studio._is_safe_path(target):
        return 403, False, "System directory access blocked."
    os.makedirs(PROJECTS_ROOT, exist_ok=True)
    if not os.path.exists(target):
        return 200, True, "0"

    files_to_index = []
    if os.path.isfile(target):
        files_to_index.append(target)
    else:
        for root_dir, dirnames, filenames in os.walk(target):
            dirnames[:] = [d for d in sorted(dirnames) if d.lower() not in _SKIP_DIRS]
            for fname in sorted(filenames):
                if os.path.splitext(fname)[1].lower() in _ALLOWED_NOTE_EXTS:
                    fpath = os.path.join(root_dir, fname)
                    if agent.studio._is_safe_path(fpath):
                        files_to_index.append(fpath)
                if len(files_to_index) >= _MAX_INDEX_FILES:
                    break
            if len(files_to_index) >= _MAX_INDEX_FILES:
                break

    indexed_chunks = 0
    for fpath in files_to_index:
        try:
            if not agent.studio._is_safe_path(fpath) or os.path.getsize(fpath) > _MAX_NOTE_BYTES:
                continue
            with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read(16000).strip()
            if len(content) < 20:
                continue
            rel = os.path.relpath(fpath, PROJECTS_ROOT)
            chunks = [content[i : i + 900] for i in range(0, min(len(content), 3600), 900)]
            for idx, chunk in enumerate(chunks):
                vec = await agent.llm.embed_text(f"Note ({rel}): {chunk}")
                if vec:
                    await asyncio.to_thread(agent.memory.store_embedding, "note", f"{rel}#{idx}", chunk, vec)
                    indexed_chunks += 1
        except Exception as exc:
            logger.debug("Note indexing skipped for %s: %s", fpath, exc)

    return 200, True, str(indexed_chunks)
