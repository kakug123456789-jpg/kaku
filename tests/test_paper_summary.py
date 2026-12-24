"""Unit tests for arXiv URL validation, Atom XML parsing, and RAG paper filing."""

import asyncio
import os
import tempfile
import unittest

from brain.memory.memory_manager import MemoryManager
from brain.tools.paper_summary import (
    build_paper_summary_prompt,
    parse_arxiv_atom_xml,
    parse_arxiv_id,
    store_paper_summary_in_rag,
)


class _FakeEmbedLLM:
    async def embed_text(self, text: str):
        return [0.25, 0.75, 0.0]


class TestPaperSummary(unittest.TestCase):
    def test_parse_arxiv_id_and_ssrf_guard(self):
        self.assertEqual(parse_arxiv_id("1706.03762"), "1706.03762")
        self.assertEqual(parse_arxiv_id("https://arxiv.org/abs/2305.10601v2"), "2305.10601v2")
        self.assertEqual(parse_arxiv_id("https://arxiv.org/pdf/1706.03762.pdf"), "1706.03762")
        # Reject non-HTTPS or non-arXiv hosts
        self.assertIsNone(parse_arxiv_id("http://arxiv.org/abs/1706.03762"))
        self.assertIsNone(parse_arxiv_id("https://169.254.169.254/latest/meta-data"))
        self.assertIsNone(parse_arxiv_id("https://evil.example/abs/1706.03762"))

    def test_parse_atom_xml_and_prompt_structure(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Attention Is All You Need</title>
            <summary>We propose the Transformer, based solely on attention mechanisms.</summary>
            <published>2017-06-12T00:00:00Z</published>
            <author><name>Ashish Vaswani</name></author>
          </entry>
        </feed>"""
        meta = parse_arxiv_atom_xml(xml)
        self.assertEqual(meta["title"], "Attention Is All You Need")
        self.assertIn("Transformer", meta["summary"])
        prompt = build_paper_summary_prompt(meta["title"], meta["summary"], meta["authors"])
        for section in ("### Problem", "### Method", "### Result", "### Relevance to you"):
            self.assertIn(section, prompt)

    def test_store_summary_in_rag_as_paper(self):
        with tempfile.TemporaryDirectory() as td:
            mm = MemoryManager(db_path=os.path.join(td, "paper.sqlite"))
            stored = asyncio.run(
                store_paper_summary_in_rag(
                    mm,
                    _FakeEmbedLLM(),
                    "arxiv:1706.03762",
                    "Attention Is All You Need",
                    "### Problem\nSeq2seq bottlenecks.\n### Method\nMulti-head self-attention.",
                )
            )
            self.assertGreaterEqual(stored, 1)
            sources = mm.list_indexed_sources()
            self.assertEqual(sources[0]["source_type"], "paper")
            self.assertEqual(sources[0]["source"], "arxiv:1706.03762")


if __name__ == "__main__":
    unittest.main()
