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
        import builtins
        from unittest.mock import patch

        orig_import = builtins.__import__

        def _block_pypdf(name, *args, **kwargs):
            if name == "pypdf" or name.startswith("pypdf."):
                raise ImportError("simulated missing pypdf")
            return orig_import(name, *args, **kwargs)

        with tempfile.TemporaryDirectory() as td:
            pdf_path = os.path.join(td, "paper.pdf")
            with open(pdf_path, "wb") as f:
                f.write(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n")
            with patch("builtins.__import__", side_effect=_block_pypdf):
                txt, warn = extract_study_text(pdf_path)
            self.assertEqual(txt, "")
            self.assertIn("pypdf", warn.lower())

    def test_pdf_real_sample_password_and_corrupted(self):
        from brain.memory.study_ingest import pypdf_available
        import pypdf
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        self.assertTrue(pypdf_available())

        def _write_text_pdf(path: str, text: str, password: str = "") -> None:
            writer = pypdf.PdfWriter()
            page = writer.add_blank_page(width=612, height=792)
            font = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})
            })
            stream = DecodedStreamObject()
            safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream.set_data(f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1"))
            page[NameObject("/Contents")] = writer._add_object(stream)
            if password:
                writer.encrypt(password, algorithm="RC4-128")
            with open(path, "wb") as f:
                writer.write(f)

        with tempfile.TemporaryDirectory() as td:
            # 1. Real readable sample PDF
            good_pdf = os.path.join(td, "attention_notes.pdf")
            _write_text_pdf(good_pdf, "Scaled dot-product attention stabilizes softmax gradients using sqrt(d_k).")
            txt, warn = extract_study_text(good_pdf)
            self.assertIsNone(warn)
            self.assertIn("Scaled dot-product attention", txt)

            # 2. Password-protected PDF fails gracefully with clear message
            locked_pdf = os.path.join(td, "locked.pdf")
            _write_text_pdf(locked_pdf, "Secret lecture slides that should not be readable.", password="study-lock-123")
            l_txt, l_warn = extract_study_text(locked_pdf)
            self.assertEqual(l_txt, "")
            self.assertIsNotNone(l_warn)
            self.assertIn("password", l_warn.lower())

            # 3. Corrupted PDF fails gracefully without crashing
            bad_pdf = os.path.join(td, "corrupted.pdf")
            with open(bad_pdf, "wb") as f:
                f.write(b"%PDF-1.7\n<<<NOT VALID OBJECT>>>\x00\xff\xfeEOF")
            b_txt, b_warn = extract_study_text(bad_pdf)
            self.assertEqual(b_txt, "")
            self.assertIsNotNone(b_warn)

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
