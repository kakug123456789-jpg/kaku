"""
KAKU Memory — Local Study Note & PDF Text Extractor
Supports .md, .txt, .rst, .py, .json, .yaml, .yml, .ipynb (cell text), and .pdf
(via optional `pypdf`, honestly reporting skipped PDFs when unavailable).
Zero cloud dependencies.
"""

from __future__ import annotations

import json
import os
import re
from typing import List, Optional, Tuple

ALLOWED_STUDY_EXTS = {".md", ".txt", ".rst", ".py", ".json", ".yaml", ".yml", ".ipynb", ".pdf"}
MAX_STUDY_FILE_BYTES = 8 * 1024 * 1024


def pypdf_available() -> bool:
    """Returns True when the optional `pypdf` package is importable."""
    try:
        import pypdf  # noqa: F401
        return True
    except ImportError:
        return False


def _extract_ipynb_text(raw: str) -> str:
    data = json.loads(raw)
    parts: List[str] = []
    for cell in data.get("cells", []):
        ctype = cell.get("cell_type", "")
        if ctype not in ("markdown", "code"):
            continue
        src = cell.get("source", "")
        text = "".join(src) if isinstance(src, list) else str(src)
        text = text.strip()
        if text:
            label = "Note" if ctype == "markdown" else "Code"
            parts.append(f"[{label}]\n{text}")
    return "\n\n".join(parts)


def _extract_pdf_text(fpath: str) -> Tuple[str, Optional[str]]:
    """
    Extracts text from a local PDF.
    Uses `pypdf` when installed; otherwise returns a clear warning instead of binary garbage.
    """
    try:
        import pypdf
    except ImportError:
        return "", "optional package 'pypdf' not installed (run: pip install pypdf)"

    try:
        reader = pypdf.PdfReader(fpath)
        if getattr(reader, "is_encrypted", False):
            # Only attempt blank-password decrypt; never guess passwords.
            try:
                dec = reader.decrypt("")
            except Exception:
                dec = 0
            if not dec:
                return "", "PDF is password-protected; unlock a local copy before indexing"
        pages: List[str] = []
        for page in reader.pages[:80]:
            txt = (page.extract_text() or "").strip()
            if txt:
                pages.append(txt)
        joined = "\n\n".join(pages).strip()
        if len(joined) < 20:
            return "", "PDF appears scanned or has no extractable text layer"
        return joined, None
    except Exception as exc:
        msg = str(exc).lower()
        if "cryptography" in msg or "aes" in msg:
            return "", "PDF uses AES encryption requiring optional package 'cryptography'"
        if "eof" in msg or "stream" in msg or "header" in msg or "pdf" in msg or "invalid" in msg:
            return "", f"PDF appears corrupted or unreadable ({exc})"
        return "", f"PDF extraction failed: {exc}"


def extract_study_text(fpath: str, max_chars: int = 16000) -> Tuple[str, Optional[str]]:
    """
    Extracts clean study text from a supported local file.
    Returns (text, warning_if_skipped).
    """
    if not os.path.isfile(fpath):
        return "", "file not found"
    ext = os.path.splitext(fpath)[1].lower()
    if ext not in ALLOWED_STUDY_EXTS:
        return "", f"unsupported extension '{ext}'"
    try:
        size = os.path.getsize(fpath)
    except OSError as exc:
        return "", f"stat failed: {exc}"
    if size > MAX_STUDY_FILE_BYTES:
        return "", f"file exceeds {MAX_STUDY_FILE_BYTES // (1024 * 1024)} MB limit"

    if ext == ".pdf":
        text, warn = _extract_pdf_text(fpath)
        return text[:max_chars], warn

    try:
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            raw = f.read(max(max_chars, 65536))
    except OSError as exc:
        return "", f"read failed: {exc}"

    if ext == ".ipynb":
        try:
            text = _extract_ipynb_text(raw)
        except Exception as exc:
            return "", f"invalid notebook JSON: {exc}"
    else:
        text = raw

    text = re.sub(r"\r\n?", "\n", text).strip()
    if len(text) < 20:
        return "", "content too short (<20 chars)"
    return text[:max_chars], None


def chunk_study_text(text: str, chunk_size: int = 900, max_chunks: int = 8) -> List[str]:
    """Splits study text into bounded overlapping-free chunks suitable for embedding."""
    clean = (text or "").strip()
    if not clean:
        return []
    out: List[str] = []
    limit = min(len(clean), chunk_size * max_chunks)
    for start in range(0, limit, chunk_size):
        piece = clean[start : start + chunk_size].strip()
        if len(piece) >= 20:
            out.append(piece)
    return out
