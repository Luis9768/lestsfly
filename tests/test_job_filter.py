"""The radar must only show IT jobs at the user's level that are open to the user."""

import json
import unittest
from dataclasses import replace
from pathlib import Path

from app.ai.classifier import classify_and_score, is_relevant_opportunity
from app.ai.job_filter import rejection_reason
from app.collectors.base import RawOpportunity
from app.config import load_config

ROOT = Path(__file__).resolve().parents[1]
TARGETS = json.loads((ROOT / "data" / "targets.json").read_text(encoding="utf-8"))
BOILERPLATE = (
    "Na Empresa Fictícia usamos tecnologia, software e sistemas modernos. "
    "Além das vagas afirmativas, as demais também são destinadas a pessoas com deficiência."
)


class TestJobFilter(unittest.TestCase):
    def reason(self, title: str, description: str = BOILERPLATE) -> str | None:
        return rejection_reason(title, description, TARGETS)

    def test_accepts_it_jobs_at_entry_level(self) -> None:
        for title in (
            "Desenvolvedor Java Júnior",
            "Desenvolvedor(a) Front-end Jr",
            "Pessoa Desenvolvedora .NET Júnior",
            "Estágio em TI",
            "Estágio em Tecnologia",
            "Estágio 2099 - Tecnologia",
            "Estágio em Desenvolvimento",
            "Analista QA Júnior",
            "Analista de Testes Júnior",
            "Analista de Suporte Júnior",
            "Estágio em Suporte",
            "Suporte ao Usuário",
            "IT Support",
            "Analista SOC Júnior",
            "Analista de Segurança Cibernética Jr",
            "Data Analytics Intern",
            "Analista de Dados Júnior",
            "Analista de Dados Júnior - Vendas",
            "Analista de Sistemas Júnior - Logística",
            "Analista de Sistemas Jr - C&A",
            "Analista de Banco de Dados Jr",
            "Desenvolvedor Júnior/Pleno",
            "Desenvolvedor Java Pleno",
            "Trainee em Tecnologia da Informação",
            "Desenvolvedor Java/Kotlin Júnior",
        ):
            with self.subTest(title):
                self.assertIsNone(self.reason(title))

    def test_rejects_non_it_jobs_even_if_description_mentions_technology(self) -> None:
        for title in (
            "Auxiliar de Logística Fictícia",
            "Analista Pleno de Crédito Fictício",
            "Agente Fictício - Consultor(a) Comercial | Diadema/SP",
            "[Banco de Talentos] Vendedor(a) Externo(a)",
            "Piloto de Avião",
            "Professor de Programação",
            "Vendedor Interno Júnior de Software",
            "Analista de Suporte Comercial",
            "Analista de Suporte ao Cliente",
        ):
            with self.subTest(title):
                self.assertEqual(self.reason(title), "Não é vaga de TI")

    def test_rejects_levels_above_the_user(self) -> None:
        for title in (
            "Engenharia de Software Sr (Java)",
            "Desenvolvedor Java Sênior",
            "Pessoa Desenvolvedora Java Especialista",
            "Staff Software Engineer",
        ):
            with self.subTest(title):
                self.assertIn("Nível acima", self.reason(title) or "")

    def test_pleno_can_be_blocked_again_in_the_settings(self) -> None:
        targets = {"job_filter": {"blocked_levels": ["pleno"]}}
        self.assertIn("pleno", rejection_reason("Desenvolvedor Java Pleno", "", targets) or "")

    def test_rejects_pcd_exclusive_but_not_inclusive_jobs(self) -> None:
        self.assertEqual(self.reason("Desenvolvedor Java Júnior (Exclusiva PcD)"), "Exclusiva para PcD")
        self.assertEqual(self.reason("Analista de Suporte TI", "Atuar com redes. Exclusivo para PCD"), "Exclusiva para PcD")
        self.assertIsNone(self.reason("Desenvolvedor Java Júnior", "PcDs são sempre bem-vindas."))
        self.assertIsNone(self.reason("Desenvolvedor Java Júnior (também para PcD)"))

    def test_concurso_with_confirmed_it_role_is_kept_only_in_the_region(self) -> None:
        cfg = replace(load_config(ROOT), gemini_api_key="", openai_api_key="")
        notice = {"kind": "concurso", "match_score": 55, "is_bank": False}
        near = {"it_role_confirmed": True, "location_tier": "sp_state"}
        self.assertTrue(is_relevant_opportunity({**notice, "extra": near}, cfg))
        self.assertFalse(is_relevant_opportunity({**notice, "extra": {**near, "location_tier": "other"}}, cfg))
        self.assertFalse(is_relevant_opportunity({**notice, "extra": {"location_tier": "sp_state"}}, cfg))

    def test_home_office_counts_like_the_capital_but_hybrid_elsewhere_does_not(self) -> None:
        cfg = replace(load_config(ROOT), gemini_api_key="", openai_api_key="")

        def relevant(title: str, modality: str, description: str = "Java") -> bool:
            raw = RawOpportunity("gupy", "1", "vaga", title, "Acme", "Recife - PE", modality, "", description,
                                 "https://acme.gupy.io/1")
            return is_relevant_opportunity(classify_and_score(raw, {}, cfg), cfg)

        self.assertTrue(relevant("Desenvolvedor Júnior", "Remoto"))
        self.assertTrue(relevant("Desenvolvedor Júnior (Home Office)", "Presencial"))
        self.assertTrue(relevant("Desenvolvedor Júnior", "Presencial", "Atuação 100% home office."))
        self.assertFalse(relevant("Desenvolvedor Júnior", "Híbrido", "Dois dias de home office"))
        self.assertFalse(relevant("Desenvolvedor Júnior", "Presencial"))

    def test_rejects_technologies_outside_the_resume(self) -> None:
        for title in ("Desenvolvedor Kotlin", "Desenvolvedor PHP Fictício", "Dev Android Fictício"):
            with self.subTest(title):
                self.assertIn("Tecnologia fora", self.reason(title) or "")


if __name__ == "__main__":
    unittest.main()
