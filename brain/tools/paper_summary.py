"""
KAKU Scholar — arXiv & Local Paper Summarization Pipeline
Produces a structured summary (Problem / Method / Result / Relevance to you)
and files it into local SQLite semantic memory (`source_type='paper'`) so it
is searchable and deletable via Study Notes & RAG Sources.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional
from urllib.parse import urlparse

import httpx

from brain.memory.study_ingest import chunk_study_text

_ARXIV_ID_RE = re.compile(r"^\d{4}\.\d{4,5}(?:v\d+)?$", re.I)
_ALLOWED_ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}
_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}


def parse_arxiv_id(raw: str) -> Optional[str]:
    """
    Extracts and strictly validates an arXiv identifier from an HTTPS arXiv URL
    or bare arXiv ID (e.g. '1706.03762'). Rejects non-arXiv URLs to avoid SSRF.
    """
    s = (raw or "").strip()
    if not s:
        return None
    if _ARXIV_ID_RE.match(s):
        return s
    parsed = urlparse(s)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in _ALLOWED_ARXIV_HOSTS:
        return None
    path = parsed.path or ""
    m = re.match(r"^/(?:abs|pdf)/(\d{4}\.\d{4,5}(?:v\d+)?)(?:\.pdf)?/?$", path, re.I)
    return m.group(1) if m else None


def parse_arxiv_atom_xml(xml_text: str) -> Dict[str, str]:
    """Parses title, authors, abstract, and published date from arXiv Atom XML."""
    if not xml_text or len(xml_text) > 512_000:
        raise ValueError("Invalid or oversized arXiv XML payload.")
    root = ET.fromstring(xml_text)
    entry = root.find("atom:entry", _ATOM_NS)
    if entry is None:
        raise ValueError("arXiv paper entry not found.")
    title = re.sub(r"\s+", " ", (entry.findtext("atom:title", default="", namespaces=_ATOM_NS) or "")).strip()
    summary = re.sub(r"\s+", " ", (entry.findtext("atom:summary", default="", namespaces=_ATOM_NS) or "")).strip()
    published = (entry.findtext("atom:published", default="", namespaces=_ATOM_NS) or "").strip()[:10]
    authors = [
        (a.findtext("atom:name", default="", namespaces=_ATOM_NS) or "").strip()
        for a in entry.findall("atom:author", _ATOM_NS)
    ]
    if not summary:
        raise ValueError("arXiv entry returned an empty abstract.")
    return {
        "title": title or "Untitled arXiv Paper",
        "authors": ", ".join(a for a in authors[:6] if a),
        "summary": summary[:12000],
        "published": published,
    }


async def fetch_arxiv_metadata(arxiv_id: str) -> Dict[str, str]:
    """Fetches metadata + abstract from the official HTTPS arXiv API."""
    clean_id = parse_arxiv_id(arxiv_id)
    if not clean_id:
        raise ValueError("Invalid arXiv URL or ID.")
    url = f"https://export.arxiv.org/api/query?id_list={clean_id}"
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return parse_arxiv_atom_xml(resp.text)


def build_paper_summary_prompt(
    title: str,
    content: str,
    authors: str = "",
    learner_profile: str = "3rd-year AI/ML B.Tech student aiming to become an AI/ML engineer",
) -> str:
    meta = f"Authors: {authors}\n" if authors else ""
    return (
        f"Summarize this research paper clearly for a {learner_profile}.\n"
        f"Title: {title}\n{meta}\n"
        f"Source Text:\n{content[:12000]}\n\n"
        "Respond strictly with these four markdown sections:\n"
        "### Problem\n"
        "### Method\n"
        "### Result\n"
        "### Relevance to you\n"
        "Be crisp, technical, and honest — state explicitly if details are missing from an abstract-only source."
    )


async def store_paper_summary_in_rag(
    memory,
    llm,
    source_ref: str,
    title: str,
    summary_text: str,
) -> int:
    """Chunks and embeds a generated paper summary under `source_type='paper'`."""
    if not memory or not llm or not hasattr(llm, "embed_text"):
        return 0
    header = f"Paper: {title}\n\n{summary_text}".strip()
    chunks = chunk_study_text(header, chunk_size=900, max_chunks=6)
    stored = 0
    for idx, ch in enumerate(chunks):
        vec = await llm.embed_text(f"Research Paper ({title}): {ch}")
        if vec:
            memory.store_embedding("paper", f"{source_ref}#{idx}", ch, vec)
            stored += 1
    return stored
