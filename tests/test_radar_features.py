"""Learning, duplicate merging, stages, documents and the daily digest, with fictional jobs."""

import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from app.ai.cover_letter import build_cover_letter
from app.ai.duplicates import is_same_job
from app.ai.preferences import MAX_ADJUST, PreferenceModel
from app.collectors.base import RawOpportunity
from app.config import load_config
from app.orchestrator import RadarOrchestrator

ROOT = Path(__file__).resolve().parents[1]
RESUME = {
    "personal": {"full_name": "ANA TESTE", "phone": "(11) 90000-0000", "email": "ana@example.com"},
    "education": [{"degree": "Técnico em TI", "institution": "Escola Fictícia", "status": "Previsão: 2099"}],
    "projects": [{"name": "Projeto X — Painel", "ats_bullets": ["Painel web em React com API em Node.js."]}],
}


def job(title: str, company: str = "Acme Tech", source: str = "gupy", **extra: str) -> dict:
    base = {"title": title, "company_or_org": company, "location": "São Paulo - SP", "source": source,
            "category": "Desenvolvimento", "modality": "Híbrido"}
    return {**base, **extra}


class TestPureRules(unittest.TestCase):
    def test_same_job_on_two_sites(self) -> None:
        a = job("Desenvolvedor(a) Java Jr")
        self.assertTrue(is_same_job(a, job("Desenvolvedor Java Júnior", "ACME Tech Ltda.", "infojobs")))
        self.assertFalse(is_same_job(a, job("Desenvolvedor Java Pleno")))
        self.assertFalse(is_same_job(a, job("Desenvolvedor Java Júnior", "Outra")))
        self.assertFalse(is_same_job(a, job("Desenvolvedor Java Júnior", location="Curitiba - PR")))

    def test_unknown_company_is_never_merged(self) -> None:
        a = job("Suporte TI", "Empresa via InfoJobs")
        self.assertFalse(is_same_job(a, dict(a)))

    def test_learning_needs_both_kinds_of_decision_and_is_bounded(self) -> None:
        java = [job("Desenvolvedor Java", f"E{i}") for i in range(8)]
        support = [job("Suporte Redes", f"S{i}", category="Suporte / Help Desk") for i in range(8)]
        self.assertEqual(PreferenceModel(java, []).adjustment(java[0])["adjust"], 0)
        model = PreferenceModel(java, support)
        liked, disliked = model.adjustment(java[0]), model.adjustment(support[0])
        self.assertTrue(0 < liked["adjust"] <= MAX_ADJUST)
        self.assertTrue(-MAX_ADJUST <= disliked["adjust"] < 0)
        self.assertIn("aprovar", liked["reasons"][0])

    def test_cover_letter_uses_only_given_facts(self) -> None:
        letter = build_cover_letter(RESUME, {**job("QA Júnior", "Empresa via InfoJobs"), "matching_skills": ["React", "Kotlin"]})
        self.assertIn("Olá!", letter)
        self.assertNotIn("Empresa via", letter)
        self.assertIn("Projeto X", letter)
        self.assertIn("Previsão: 2099", letter)
        self.assertIn("React", letter)
        self.assertNotIn("Kotlin", letter)


class TestFlow(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="radar_feat_"))
        (self.tmp / "data").mkdir()
        shutil.copy(ROOT / "data" / "targets.json", self.tmp / "data")
        (self.tmp / "data" / "master_resume.json").write_text(json.dumps(RESUME), encoding="utf-8")
        self.orch = RadarOrchestrator(replace(load_config(self.tmp), apply_mode="dry_run", notify_mode="digest", digest_hour=18,
                    telegram_bot_token="", telegram_chat_id="", gemini_api_key="", openai_api_key=""))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _add(self, title: str, source: str = "gupy", company: str = "Acme Tech") -> int:
        raw = RawOpportunity(source, title + source, "vaga", title, company, "São Paulo - SP", "Híbrido",
                             "Não informado", "Java", f"https://x.gupy.io/{source}/{len(title)}")
        scored, _ = self.orch._evaluate(raw, RESUME, self.orch._preferences([]))
        return self.orch.db.upsert_opportunity(scored)[0]

    def test_refilter_hides_misfits_and_merges_duplicates(self) -> None:
        first = self._add("Desenvolvedor Java Júnior")
        second = self._add("Desenvolvedor Java Jr", "infojobs")
        sales = self._add("Vendedor Externo")
        result = self.orch.refilter_pending()
        self.assertEqual(result["kept"], 1)
        self.assertEqual(self.orch.db.get_opportunity(second)["status"], "DUPLICATE")
        self.assertEqual(self.orch.db.get_opportunity(sales)["status"], "FILTERED")
        self.assertEqual(self.orch.db.get_opportunity(first)["also_on"][0]["source"], "infojobs")

    def test_copy_of_an_applied_job_cannot_be_approved(self) -> None:
        first = self._add("Desenvolvedor Java Júnior")
        self.orch.mark_applied(first)
        copy = self._add("Desenvolvedor Java Jr", "infojobs")
        self.orch.refilter_pending()
        self.assertEqual(self.orch.db.get_opportunity(copy)["status"], "DUPLICATE")
        self.assertFalse(self.orch.approve_opportunity(copy)["ok"])
        self.assertFalse(self.orch.approve_opportunity(first)["ok"])

    def test_ignoring_a_sent_job_cannot_reopen_it(self) -> None:
        opp_id = self._add("Desenvolvedor Java Júnior")
        self.orch.mark_applied(opp_id)
        self.assertFalse(self.orch.ignore_opportunity(opp_id)["ok"])
        self.assertFalse(self.orch.approve_opportunity(opp_id)["ok"])

    def test_late_writes_do_not_undo_the_users_decision(self) -> None:
        opp_id = self._add("Desenvolvedor Java Júnior")
        self.orch.ignore_opportunity(opp_id)
        self.assertFalse(self.orch.db.update_status(opp_id, "NOTIFIED", expected="NEW"))
        self.assertEqual(self.orch.db.get_opportunity(opp_id)["status"], "IGNORED")

    def test_stage_requires_sent_application_and_interview_creates_questions(self) -> None:
        opp_id = self._add("Desenvolvedor Java Júnior")
        self.assertFalse(self.orch.set_stage(opp_id, "entrevista")["ok"])
        self.orch.mark_applied(opp_id)
        self.assertEqual(self.orch.db.get_opportunity(opp_id)["stage"], "enviada")
        self.assertFalse(self.orch.set_stage(opp_id, "qualquer")["ok"])
        self.assertTrue(self.orch.set_stage(opp_id, "entrevista")["ok"])
        opp = self.orch.db.get_opportunity(opp_id)
        self.assertEqual(opp["stage"], "entrevista")
        self.assertIn("Projeto X", Path(opp["documents"]["interview"]).read_text(encoding="utf-8"))

    def test_digest_is_sent_once_a_day_after_the_hour(self) -> None:
        self._add("Desenvolvedor Java Júnior")
        sent: list[int] = []

        class FakeNotifier:
            enabled = True
            accept = False

            def send_digest(self, opps: list, total: int) -> bool:
                sent.append(total)
                return self.accept

        self.orch.notifier = FakeNotifier()
        self.assertFalse(self.orch.send_digest_if_due(datetime(2027, 1, 4, 17, 59)))
        self.assertFalse(self.orch.send_digest_if_due(datetime(2027, 1, 4, 18, 0)))  # Telegram refused
        self.orch.notifier.accept = True
        self.assertTrue(self.orch.send_digest_if_due(datetime(2027, 1, 4, 18, 1)))
        self.assertFalse(self.orch.send_digest_if_due(datetime(2027, 1, 4, 19, 0)))
        self.assertEqual(sent, [1, 1])


if __name__ == "__main__":
    unittest.main()
