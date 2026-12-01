"""
KAKU — Mode 7 Study Mode Internet Research Engine
Fast, privacy-safe read-only web & Wikipedia search for academic studying and exam prep.
"""

import asyncio
import html
import logging
import re
import urllib.parse
from html.parser import HTMLParser
from typing import Dict, List

import httpx

logger = logging.getLogger("KakuStudy")

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)
_WIKI_USER_AGENT = "KAKU-DesktopAssistant/1.0 (https://github.com/kaku-local; kaku@example.com)"


class _DDGResultParser(HTMLParser):
    """Lightweight HTML parser for DuckDuckGo Lite search results."""

    def __init__(self, max_results: int = 5):
        super().__init__()
        self.max_results = max_results
        self.results: List[Dict[str, str]] = []
        self._in_title = False
        self._in_snippet = False
        self._cur_title: List[str] = []
        self._cur_url: str = ""
        self._cur_snippet: List[str] = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        cls = attr_map.get("class", "")
        if tag == "a" and ("result-link" in cls or "result__a" in cls):
            # Flush any prior pending link if it had no snippet
            if self._cur_url and self._cur_title and len(self.results) < self.max_results:
                self._flush_current()
            self._in_title = True
            self._cur_title = []
            self._cur_snippet = []
            href = attr_map.get("href", "")
            if "uddg=" in href:
                parsed = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                href = parsed.get("uddg", [href])[0]
            if href.startswith("//"):
                href = "https:" + href
            self._cur_url = href
        elif tag in ("td", "a", "div", "span") and ("result-snippet" in cls or "result__snippet" in cls):
            self._in_snippet = True
            self._cur_snippet = []

    def _flush_current(self):
        title = re.sub(r"\s+", " ", html.unescape("".join(self._cur_title))).strip()
        snippet = re.sub(r"\s+", " ", html.unescape("".join(self._cur_snippet))).strip()
        if title and self._cur_url and len(self.results) < self.max_results:
            self.results.append({
                "title": title,
                "url": self._cur_url,
                "snippet": snippet,
                "source": "Web",
            })
        self._cur_title = []
        self._cur_url = ""
        self._cur_snippet = []

    def handle_endtag(self, tag):
        if tag == "a" and self._in_title:
            self._in_title = False
        elif tag in ("td", "a", "div", "span") and self._in_snippet:
            self._in_snippet = False
            self._flush_current()

    def handle_data(self, data):
        if self._in_title:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)

    def close(self):
        super().close()
        if self._cur_url and self._cur_title:
            self._flush_current()


class _ReadableTextParser(HTMLParser):
    """Strips boilerplate tags and extracts clean study text paragraphs from a webpage."""

    _SKIP_TAGS = {"script", "style", "noscript", "nav", "header", "footer", "aside", "svg"}

    def __init__(self, max_chars: int = 2400):
        super().__init__()
        self.max_chars = max_chars
        self._skip_depth = 0
        self._chunks: List[str] = []
        self._total = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag):
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data):
        if self._skip_depth > 0 or self._total >= self.max_chars:
            return
        cleaned = re.sub(r"\s+", " ", html.unescape(data)).strip()
        if len(cleaned) >= 24:
            self._chunks.append(cleaned)
            self._total += len(cleaned) + 1

    def get_text(self) -> str:
        joined = " ".join(self._chunks)
        return joined[:self.max_chars].strip()


class StudyResearcher:
    """Async read-only internet search & summary fetcher for KAKU Mode 7 (Study Mode)."""

    @staticmethod
    def should_auto_research(user_text: str) -> bool:
        """Determines whether a Study Mode query benefits from live web grounding."""
        low = user_text.lower().strip()
        if len(low) <= 4:
            return False
        smalltalk = {
            "hi", "hello", "hey", "thanks", "thank you", "good morning", "good evening",
            "how are you", "who are you", "ok", "okay", "yes", "no", "cancel",
        }
        if low in smalltalk or any(low.startswith(p) for p in ("open ", "close ", "set volume", "mute", "unmute", "what time", "system status")):
            return False
        return True

    @staticmethod
    def _normalize_study_query(query: str) -> str:
        """Strips conversational framing so web and Wikipedia searches hit core concepts cleanly."""
        q = query.strip().rstrip("?.! ")
        prefixes = (
            r"^(?:search\s+(?:the\s+)?(?:internet|web|online)\s+for|look\s+up|research|study)\s+",
            r"^(?:can\s+you\s+|could\s+you\s+|please\s+)+",
            r"^(?:briefly\s+|clearly\s+|quickly\s+)+",
            r"^(?:explain(?:\s+to\s+me)?|teach\s+me(?:\s+about)?|tell\s+me\s+about|summarize|help\s+me\s+understand)\s+",
            r"^(?:what\s+is|what\s+are|how\s+does|how\s+do|why\s+is)\s+",
        )
        for pat in prefixes:
            q = re.sub(pat, "", q, flags=re.IGNORECASE).strip()
        return q or query.strip()

    async def _search_wikipedia(self, client: httpx.AsyncClient, query: str) -> List[Dict[str, str]]:
        """Queries Wikipedia full-text search + REST summary API for fast academic references."""
        headers = {"User-Agent": _WIKI_USER_AGENT}
        try:
            resp = await client.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": query,
                    "srlimit": 2,
                    "format": "json",
                },
                headers=headers,
            )
            resp.raise_for_status()
            hits = resp.json().get("query", {}).get("search", [])
            results: List[Dict[str, str]] = []
            for item in hits[:2]:
                title = item.get("title", "")
                if not title:
                    continue
                slug = urllib.parse.quote(title.replace(" ", "_"), safe="")
                sum_resp = await client.get(
                    f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}",
                    headers=headers,
                )
                if sum_resp.status_code == 200:
                    sdata = sum_resp.json()
                    extract = (sdata.get("extract") or "").strip()
                    if extract:
                        results.append({
                            "title": sdata.get("title", title),
                            "url": sdata.get("content_urls", {}).get("desktop", {}).get("page", f"https://en.wikipedia.org/wiki/{slug}"),
                            "snippet": extract[:650],
                            "source": "Wikipedia",
                        })
            return results
        except Exception as e:
            logger.debug("Wikipedia search skipped (%s)", e)
            return []

    async def _search_ddg(self, client: httpx.AsyncClient, query: str, max_results: int = 4) -> List[Dict[str, str]]:
        """Queries DuckDuckGo Lite HTML search for live web references."""
        try:
            resp = await client.get(
                "https://lite.duckduckgo.com/lite/",
                params={"q": query},
                headers={"User-Agent": _USER_AGENT},
            )
            resp.raise_for_status()
            parser = _DDGResultParser(max_results=max_results)
            parser.feed(resp.text)
            parser.close()
            return parser.results
        except Exception as e:
            logger.debug("DuckDuckGo search skipped (%s)", e)
            return []

    async def _fetch_page_excerpt(self, client: httpx.AsyncClient, url: str, max_chars: int = 1600) -> str:
        try:
            resp = await client.get(url, headers={"User-Agent": _USER_AGENT})
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "").lower()
            if "html" not in ctype and "text" not in ctype:
                return ""
            parser = _ReadableTextParser(max_chars=max_chars)
            parser.feed(resp.text[:150000])
            return parser.get_text()
        except Exception:
            return ""

    async def search_and_gather(self, query: str, max_sources: int = 5) -> Dict[str, object]:
        """
        Concurrently searches Wikipedia and DuckDuckGo and optionally pulls a deeper excerpt
        from the top web result, returning structured sources + LLM grounding context.
        """
        clean_q = self._normalize_study_query(query)

        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            wiki_task = self._search_wikipedia(client, clean_q)
            ddg_task = self._search_ddg(client, clean_q, max_results=4)
            wiki_res, ddg_res = await asyncio.gather(wiki_task, ddg_task, return_exceptions=True)

            combined: List[Dict[str, str]] = []
            seen_urls: set = set()
            for bucket in (wiki_res, ddg_res):
                if isinstance(bucket, list):
                    for item in bucket:
                        u = item.get("url", "")
                        if u and u not in seen_urls:
                            seen_urls.add(u)
                            combined.append(item)

            combined = combined[:max_sources]

            # Pull a richer excerpt from the top web article if Wikipedia didn't give enough
            if combined and not any(s.get("source") == "Wikipedia" and len(s.get("snippet", "")) > 250 for s in combined):
                top_web = next((s for s in combined if s.get("source") == "Web"), None)
                if top_web:
                    excerpt = await self._fetch_page_excerpt(client, top_web["url"], max_chars=1400)
                    if len(excerpt) > len(top_web.get("snippet", "")):
                        top_web["snippet"] = excerpt[:900]

        if not combined:
            return {
                "ok": False,
                "query": clean_q,
                "sources": [],
                "context": "",
            }

        lines = [f"[LIVE INTERNET STUDY SOURCES for '{clean_q}']"]
        for i, src in enumerate(combined, start=1):
            lines.append(f"{i}. {src['title']} ({src['source']} | {src['url']}): {src['snippet']}")

        return {
            "ok": True,
            "query": clean_q,
            "sources": combined,
            "context": "\n".join(lines),
        }
