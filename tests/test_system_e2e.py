"""End-to-end integration tests for classification, vault, tailoring, concurso .ics, and approval flow."""

import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from pypdf import PdfReader

from app.ai.classifier import classify_and_score, is_relevant_opportunity
from app.ai.resume_tailor import tailor_resume_for_opportunity
from app.collectors.base import RawOpportunity
from app.config import load_config
from app.orchestrator import RadarOrchestrator
from app.security.vault import LocalVault

ROOT = Path(__file__).resolve().parents[1]


class TestSystemE2E(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="radar_test_"))
        (self.tmp_dir / "data").mkdir()
        shutil.copy(ROOT / "data" / "targets.json", self.tmp_dir / "data")
        shutil.copy(ROOT / "data" / "master_resume.example.json", self.tmp_dir / "data" / "master_resume.json")
        # Never inherit the real .env: a test must not message anyone or open the browser.
        self.cfg = replace(
            load_config(self.tmp_dir), apply_mode="dry_run", telegram_bot_token="", telegram_chat_id="",
            gemini_api_key="", openai_api_key="",
        )
        self.orch = RadarOrchestrator(self.cfg)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_dpapi_vault_roundtrip(self) -> None:
        vault = LocalVault(self.tmp_dir / "vault")
        vault.set_credentials("infojobs", "ana@example.com", "segredo-123")
        loaded = vault.get_credentials("infojobs")
        self.assertEqual(loaded, {"username": "ana@example.com", "password": "segredo-123"})

    def test_classifier_prioritizes_diadema_and_banks(self) -> None:
        master = json.loads((self.tmp_dir / "data" / "master_resume.json").read_text(encoding="utf-8"))
        raw = RawOpportunity(
            source="gupy",
            external_id="bank-123",
            kind="vaga",
            title="Desenvolvedor Java Júnior",
            company_or_org="Itaú Unibanco",
            location="Diadema - SP",
            modality="Híbrido",
            salary_text="R$ 5.500,00",
            description="Atuação com Java, Spring Boot, PostgreSQL, Docker e AWS no setor bancário.",
            raw_url="https://example.com/vaga/123",
        )
        scored = classify_and_score(raw, master, self.cfg)
        self.assertTrue(scored["is_bank"])
        self.assertGreaterEqual(scored["match_score"], 85)
        self.assertTrue(is_relevant_opportunity(scored, self.cfg))

    def test_classifier_rejects_false_positive_substrings(self) -> None:
        master = json.loads((self.tmp_dir / "data" / "master_resume.json").read_text(encoding="utf-8"))
        raw = RawOpportunity(
            source="remotive",
            external_id="noise-1",
            kind="vaga",
            title="Inside Sales & International Office Assistant",
            company_or_org="Global Media Corp",
            location="Worldwide",
            modality="Remoto",
            salary_text="Não informado",
            description="Support our internal team with copywriting, customer response and interviews.",
            raw_url="https://example.com/noise/1",
        )
        scored = classify_and_score(raw, master, self.cfg)
        self.assertFalse(scored["is_bank"])
        self.assertFalse(is_relevant_opportunity(scored, self.cfg))

    def test_one_click_approve_vaga_and_concurso(self) -> None:
        master = json.loads((self.tmp_dir / "data" / "master_resume.json").read_text(encoding="utf-8"))

        # 1) Approve IT bank job -> generates tailored ATS + Descriptive PDF/DOCX
        raw_vaga = RawOpportunity(
            source="linkedin",
            external_id="vaga-999",
            kind="vaga",
            title="Analista QA Júnior - Automação Playwright",
            company_or_org="Banco Pan",
            location="São Paulo - SP",
            modality="Híbrido",
            salary_text="R$ 5.000,00",
            description="Testes automatizados E2E com Playwright, TypeScript, C# e Docker.",
            raw_url="https://example.com/vaga/999",
        )
        scored_vaga = classify_and_score(raw_vaga, master, self.cfg)
        vaga_id, is_new = self.orch.db.upsert_opportunity(scored_vaga)
        self.assertTrue(is_new)
        # Deduplication check
        vaga_id_2, is_new_2 = self.orch.db.upsert_opportunity(scored_vaga)
        self.assertFalse(is_new_2)
        self.assertEqual(vaga_id, vaga_id_2)

        res_vaga = self.orch.approve_opportunity(vaga_id)
        self.assertTrue(res_vaga["ok"])
        self.assertEqual(res_vaga["status"], "PAUSED_NEEDS_USER")

        ats_pdf = Path(res_vaga["generated"]["ats"]["pdf"])
        desc_pdf = Path(res_vaga["generated"]["descriptive"]["pdf"])
        self.assertTrue(ats_pdf.exists())
        self.assertTrue(desc_pdf.exists())

        extracted = "\n".join(p.extract_text() or "" for p in PdfReader(str(ats_pdf)).pages)
        self.assertIn("Projeto Alfa", extracted)
        self.assertIn("Projeto Beta", extracted)
        self.assertTrue(ats_pdf.name.startswith("Ana_Exemplo_"))

        # 2) Approve Concurso TI -> generates .ics with VALARM + study gaps
        raw_concurso = RawOpportunity(
            source="pci_concursos",
            external_id="bb-ti-2026",
            kind="concurso",
            title="Banco do Brasil — Agente de Tecnologia (TI)",
            company_or_org="Banco do Brasil / Cesgranrio",
            location="Nacional / SP",
            modality="Presencial",
            salary_text="R$ 5.436,03",
            description="Edital com conteúdo em Java, SQL, Segurança da Informação e Linux. Prova 20/03/2027.",
            raw_url="https://example.com/edital/bb",
        )
        scored_conc = classify_and_score(raw_concurso, master, self.cfg)
        conc_id, _ = self.orch.db.upsert_opportunity(scored_conc)
        res_conc = self.orch.approve_opportunity(conc_id)
        self.assertTrue(res_conc["ok"])
        self.assertEqual(res_conc["status"], "SAVED_RADAR")
        ics_path = Path(res_conc["ics_path"])
        self.assertTrue(ics_path.exists())
        ics_text = ics_path.read_text(encoding="utf-8")
        self.assertIn("BEGIN:VALARM", ics_text)

    def test_tailor_preserves_invariants(self) -> None:
        master = json.loads((self.tmp_dir / "data" / "master_resume.json").read_text(encoding="utf-8"))
        tailored = tailor_resume_for_opportunity(
            master,
            {
                "title": "Desenvolvedor .NET Júnior",
                "company_or_org": "Bradesco",
                "category": "Desenvolvimento",
                "is_bank": True,
                "matching_skills": ["C#", ".NET", "PostgreSQL"],
                "description": "C# ASP.NET Core e PostgreSQL.",
            },
            self.cfg,
        )
        self.assertEqual(
            [e["company"] for e in tailored["experiences"]],
            [e["company"] for e in master["experiences"]],
        )


if __name__ == "__main__":
    unittest.main()
