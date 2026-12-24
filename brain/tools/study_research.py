"""
KAKU — Mode 3 Scholar Internet Research Engine
Fast, privacy-safe read-only web & Wikipedia search for academic studying and exam prep.
"""

import asyncio
import html
import logging
import re
import time
import urllib.parse
from html.parser import HTMLParser
from typing import Dict, List, Tuple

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
    """Async read-only internet search & summary fetcher for KAKU Mode 3 (Scholar)."""

    _CACHE_TTL_S = 300.0
    _MAX_CACHE_ENTRIES = 32

    def __init__(self):
        self._cache: Dict[str, Tuple[float, Dict[str, object]]] = {}
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    def _get_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._client.is_closed or self._client_loop is not loop:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(6.5, connect=3.5),
                follow_redirects=True,
                limits=httpx.Limits(max_keepalive_connections=6, max_connections=12),
            )
            self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            try:
                await self._client.aclose()
            except Exception:
                pass
        self._client = None
        self._client_loop = None

    _CONVERSATIONAL_FILLER = {
        "hi", "hello", "hey", "thanks", "thank you", "good morning", "good evening",
        "good night", "how are you", "who are you", "ok", "okay", "yes", "no", "cancel",
        "aloha", "cool", "nice", "great", "awesome", "alright", "fine", "noted", "got it",
        "hold on", "wait a second", "one second", "one minute", "never mind",
    }
    _KNOWLEDGE_INTENT_RE = re.compile(
        r"\b(what|why|how|when|where|which|who|explain|teach|define|compare|difference|"
        r"summarize|quiz|proof|prove|derive|complexity|algorithm|formula|example|code|"
        r"implement|architecture|theory|search|research|study|concept|meaning)\b",
        re.IGNORECASE,
    )
    _PERSONAL_CHAT_RE = re.compile(
        r"^(?:i'm|i am|i will|i'll|i want you to|now listen|listen to me|don't answer|"
        r"going to|need to|gonna|just|taking a|let me|brb|wait|pause|hold|so basically)\b",
        re.IGNORECASE,
    )

    @staticmethod
    def should_auto_research(user_text: str) -> bool:
        """Triggers live web research only for genuine knowledge/study queries, never casual remarks."""
        low = user_text.lower().strip().rstrip(".!")
        if len(low) <= 4 or low in StudyResearcher._CONVERSATIONAL_FILLER:
            return False
        if any(low.startswith(p) for p in ("open ", "close ", "set volume", "mute", "unmute", "what time", "system status", "switch to ")):
            return False
        if StudyResearcher._PERSONAL_CHAT_RE.search(low) and "?" not in user_text:
            return False
        if "?" in user_text or StudyResearcher._KNOWLEDGE_INTENT_RE.search(low):
            # Avoid firing web search on long spoken monologues (>20 words) unless it's a direct question
            if "?" not in user_text and len(low.split()) > 20:
                return False
            return True
        # Require at least 3 meaningful non-trivial words for short keyword/topic lookups
        words = [w for w in re.findall(r"[a-zA-Z0-9]+", low) if len(w) >= 3]
        return 3 <= len(words) <= 10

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
            hits = resp.json().get("query", {}).get("search", [])[:2]

            async def _fetch_wiki_summary(item: dict):
                title = item.get("title", "")
                if not title:
                    return None
                slug = urllib.parse.quote(title.replace(" ", "_"), safe="")
                sum_resp = await client.get(
                    f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}",
                    headers=headers,
                )
                if sum_resp.status_code != 200:
                    return None
                sdata = sum_resp.json()
                extract = (sdata.get("extract") or "").strip()
                if not extract:
                    return None
                return {
                    "title": sdata.get("title", title),
                    "url": sdata.get("content_urls", {}).get("desktop", {}).get("page", f"https://en.wikipedia.org/wiki/{slug}"),
                    "snippet": extract[:460],
                    "source": "Wikipedia",
                }

            gathered = await asyncio.gather(
                *[_fetch_wiki_summary(item) for item in hits],
                return_exceptions=True,
            )
            return [r for r in gathered if isinstance(r, dict)]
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

    async def search_and_gather(self, query: str, max_sources: int = 3) -> Dict[str, object]:
        """
        Concurrently searches Wikipedia and DuckDuckGo with TTL caching and tight timeouts
        for sub-second Study Mode grounding.
        """
        clean_q = self._normalize_study_query(query)
        cache_key = clean_q.lower()
        now = time.time()
        cached = self._cache.get(cache_key)
        if cached and (now - cached[0]) < self._CACHE_TTL_S:
            return dict(cached[1])

        client = self._get_client()
        wiki_task = self._search_wikipedia(client, clean_q)
        ddg_task = self._search_ddg(client, clean_q, max_results=3)
        wiki_res, ddg_res = await asyncio.gather(wiki_task, ddg_task, return_exceptions=True)

        combined: List[Dict[str, str]] = []
        seen_urls: set = set()
        for bucket in (wiki_res, ddg_res):
            if isinstance(bucket, list):
                for item in bucket:
                    u = item.get("url", "")
                    if u and u not in seen_urls:
                        seen_urls.add(u)
                        item["snippet"] = (item.get("snippet") or "")[:420]
                        combined.append(item)

        combined = combined[:max_sources]

        # Only fetch page body if total snippet material is genuinely sparse
        total_snippet_len = sum(len(s.get("snippet", "")) for s in combined)
        if combined and total_snippet_len < 160:
            top_web = next((s for s in combined if s.get("source") == "Web"), None)
            if top_web:
                excerpt = await self._fetch_page_excerpt(client, top_web["url"], max_chars=900)
                if len(excerpt) > len(top_web.get("snippet", "")):
                    top_web["snippet"] = excerpt[:450]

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

        payload = {
            "ok": True,
            "query": clean_q,
            "sources": combined,
            "context": "\n".join(lines),
        }
        if len(self._cache) >= self._MAX_CACHE_ENTRIES:
            oldest_key = min(self._cache, key=lambda k: self._cache[k][0])
            self._cache.pop(oldest_key, None)
        self._cache[cache_key] = (now, payload)
        return dict(payload)
