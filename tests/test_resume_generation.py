"""Base resume generation from the fictional example, with text extraction as an ATS would do."""

import io
import tempfile
import unittest
from pathlib import Path

from pypdf import PdfReader

from app.documents.renderer import build_both_base_formats, candidate_file_prefix

ROOT = Path(__file__).resolve().parents[1]


class TestBaseResumeGeneration(unittest.TestCase):
    def test_generates_both_formats_with_all_facts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="radar_cv_") as tmp:
            outputs = build_both_base_formats(ROOT / "data" / "master_resume.example.json", Path(tmp))
            for mode in ("ats", "descriptive"):
                with self.subTest(mode):
                    self.assertTrue(outputs[mode]["docx"].exists())
                    self.assertTrue(outputs[mode]["pdf"].name.startswith("Ana_Exemplo_"))
                    text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(outputs[mode]["pdf"].read_bytes())).pages)
                    for term in ("Projeto Alfa", "Projeto Beta", "20%", "Playwright", "Inglês: Intermediário"):
                        self.assertIn(term.lower(), text.lower())

    def test_file_prefix_is_ascii_and_never_empty(self) -> None:
        self.assertEqual(candidate_file_prefix({"personal": {"full_name": "JOÃO DE SOUZA"}}), "Joao_De")
        self.assertEqual(candidate_file_prefix({"personal": {}}), "Curriculo")


if __name__ == "__main__":
    unittest.main()
