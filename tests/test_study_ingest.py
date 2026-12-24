"""Unit tests for local study note/PDF ingestion and RAG source management."""

import json
import os
import tempfile
import unittest

from brain.memory.memory_manager import MemoryManager
from brain.memory.study_ingest import chunk_study_text, extract_study_text


class TestStudyIngest(unittest.TestCase):
    def test_extract_markdown_and_ipynb(self):
        with tempfile.TemporaryDirectory() as td:
            md_path = os.path.join(td, "transformers.md")
            with open(md_path, "w", encoding="utf-8") as f:
                f.write("# Attention\nScaled dot-product attention uses Q, K, V matrices.")
            txt, warn = extract_study_text(md_path)
            self.assertIsNone(warn)
            self.assertIn("Scaled dot-product attention", txt)
            self.assertGreaterEqual(len(chunk_study_text(txt)), 1)

            nb_path = os.path.join(td, "lecture.ipynb")
            nb = {
                "cells": [
                    {"cell_type": "markdown", "source": ["# Backpropagation\nChain rule overview."]},
                    {"cell_type": "code", "source": ["def grad(x):\n    return 2 * x"]},
                ]
            }
            with open(nb_path, "w", encoding="utf-8") as f:
                json.dump(nb, f)
            nb_txt, nb_warn = extract_study_text(nb_path)
            self.assertIsNone(nb_warn)
            self.assertIn("[Note]", nb_txt)
            self.assertIn("def grad(x):", nb_txt)

    def test_pdf_gracefully_warns_without_pypdf(self):
        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "paper.pdf")
            with open(pdf_path, "wb") as f:
                f.write(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n")
            txt, warn = extract_study_text(pdf_path)
            # Whether pypdf is installed or not, never returns binary garbage
            self.assertNotIn("%PDF-1.4", txt)
            if not txt:
                self.assertIsNotNone(warn)

    def test_list_and_delete_indexed_sources_clears_cache(self):
        with tempfile.TemporaryDirectory() as td:
            mm = MemoryManager(db_path=os.path.join(td, "mem.db"))
            mm.store_embedding("study_note", "ml/notes.md#0", "Gradient descent updates weights iteratively.", [1.0, 0.0, 0.0])
            mm.store_embedding("study_note", "ml/notes.md#1", "Learning rate controls step size during optimization.", [0.8, 0.2, 0.0])
            mm.store_embedding("paper", "arxiv:1706.03762#0", "Attention Is All You Need introduces the Transformer.", [0.0, 1.0, 0.0])

            # Warm cache
            hits = mm.search_semantic([1.0, 0.0, 0.0], top_k=2, min_score=0.2)
            self.assertTrue(any("notes.md" in h["source_ref"] for h in hits))
            self.assertIsNotNone(mm._vec_cache)

            sources = mm.list_indexed_sources()
            self.assertEqual(len(sources), 2)
            ml_src = next(s for s in sources if s["source"] == "ml/notes.md")
            self.assertEqual(ml_src["chunks"], 2)

            # Keyword fallback works offline
            kw_hits = mm.search_study_keyword("transformer attention")
            self.assertTrue(any("1706.03762" in h["source_ref"] for h in kw_hits))

            deleted = mm.delete_indexed_source("study_note", "ml/notes.md")
            self.assertEqual(deleted, 2)
            self.assertIsNone(mm._vec_cache)
            self.assertEqual(len(mm.list_indexed_sources()), 1)


if __name__ == "__main__":
    unittest.main()
