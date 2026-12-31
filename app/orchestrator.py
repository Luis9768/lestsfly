"""System orchestrator coordinating parallel collection, classification, notifications, and 1-click actions."""

from __future__ import annotations

import html
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import fields
from datetime import datetime, timezone
from typing import Any

from app.ai.classifier import classify_and_score, is_relevant_opportunity
from app.ai.duplicates import find_duplicate
from app.ai.interview_prep import build_interview_prep
from app.ai.preferences import PreferenceModel
from app.appliers.apply_worker import ACTIVE, ApplyWorker
from app.appliers.browser_applier import APPLIED, PAUSED, UNCONFIRMED
from app.appliers.concurso_tracker import handle_concurso_approval
from app.appliers.job_applier import handle_job_approval, job_output_dir
from app.collectors.base import RawOpportunity
from app.collectors.concursos_ti import collect_all_concursos
from app.collectors.jobs_aggregators import collect_all_aggregators
from app.collectors.jobs_portals import collect_all_portals
from app.config import AppConfig, load_config
from app.database import Database
from app.documents.renderer import load_resume
from app.notifications.telegram_bot import TelegramNotifier
from app.security.vault import LocalVault


STAGES = ("enviada", "visualizada", "entrevista", "recusada")


class RadarOrchestrator:
    """Coordinates periodic discovery cycles and 1-click user approvals."""

    def __init__(self, cfg: AppConfig | None = None) -> None:
        self.cfg = cfg or load_config()
        self.db = Database(self.cfg.db_path)
        self.vault = LocalVault(self.cfg.data_dir / ".vault")
        self.notifier = TelegramNotifier(self.cfg)
        self.worker = ApplyWorker(self.cfg, self.db, self.vault, self._send_apply_update)
        self._approving: set[int] = set()
        self._approving_lock = threading.Lock()
        self._discovery_lock = threading.Lock()

    def _send_apply_update(self, message: str, waiting_opp_id: int | None) -> None:
        """Forward worker progress; when it waits for the user, include the action buttons."""
        if waiting_opp_id is None:
            self.notifier.send_status_message(message)
        else:
            self.notifier.send_waiting_message(message, waiting_opp_id)

    def _load_master_resume(self) -> dict[str, Any]:
        return load_resume(self.cfg.master_resume_path)

    def run_discovery_cycle(self) -> dict[str, Any]:
        """Collect jobs and concursos concurrently, score them, persist new ones, and notify."""
        # One at a time: two overlapping scans would not see each other's duplicates.
        with self._discovery_lock:
            return self._discover()

    def _discover(self) -> dict[str, Any]:
        started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        master_resume = self._load_master_resume()

        collector_tasks = {
            "aggregators": lambda: collect_all_aggregators(self.cfg.targets),
            "portals": collect_all_portals,
            "concursos": collect_all_concursos,
        }

        raw_items: list[RawOpportunity] = []
        errors: list[str] = []

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = {pool.submit(fn): name for name, fn in collector_tasks.items()}
            for fut in as_completed(futures):
                name = futures[fut]
                try:
                    batch, errs = fut.result()
                    raw_items.extend(batch)
                    errors.extend(errs)
                except Exception as exc:
                    errors.append(f"{name}: {exc}")

        new_count = 0
        notified_count = 0
        relevant_count = 0
        rejected: Counter[str] = Counter()

        known = self._known_jobs()
        preferences = self._preferences(known)
        for raw in raw_items:
            scored, relevant = self._evaluate(raw, master_resume, preferences)
            if not relevant:
                rejected[self._rejection_label(scored)] += 1
                continue
            relevant_count += 1
            scored["status"] = "NEW"
            opp_id, is_new = self.db.upsert_opportunity(scored)
            if not is_new:
                continue
            saved_opp = self.db.get_opportunity(opp_id)
            if scored["kind"] == "vaga":
                original = find_duplicate(saved_opp, known)
                if original:
                    self.db.mark_duplicate(opp_id, original["id"])
                    rejected["Repetida em outro site"] += 1
                    continue
                known.append(saved_opp)
            new_count += 1
            if self.cfg.notify_mode == "each" and self.notifier.send_opportunity_card(saved_opp):
                self.db.update_status(opp_id, "NOTIFIED", expected="NEW")
                notified_count += 1

        finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.db.log_run(
            started_at=started_at,
            finished_at=finished_at,
            collected_count=len(raw_items),
            new_count=new_count,
            notified_count=notified_count,
            errors=errors,
        )
        return {
            "started_at": started_at,
            "finished_at": finished_at,
            "collected_count": len(raw_items),
            "relevant_count": relevant_count,
            "rejected": dict(rejected.most_common()),
            "new_count": new_count,
            "notified_count": notified_count,
            "errors": errors,
        }

    def _known_jobs(self) -> list[dict[str, Any]]:
        """Jobs shown to the user at some point; hidden ones must not swallow a new posting."""
        return [
            opp
            for opp in self.db.list_opportunities(kind="vaga", limit=100_000)
            if opp["status"] not in ("FILTERED", "DUPLICATE")
        ]

    @staticmethod
    def _preferences(known: list[dict[str, Any]]) -> PreferenceModel:
        undecided = ("NEW", "NOTIFIED", "IGNORED")
        return PreferenceModel(
            approved=[opp for opp in known if opp["status"] not in undecided],
            ignored=[opp for opp in known if opp["status"] == "IGNORED"],
        )

    def _evaluate(
        self, raw: RawOpportunity, master_resume: dict[str, Any], preferences: PreferenceModel
    ) -> tuple[dict[str, Any], bool]:
        """Return the scored job and whether it is relevant. Learning changes the order, never hides a job."""
        scored = classify_and_score(raw, master_resume, self.cfg)
        relevant = is_relevant_opportunity(scored, self.cfg)
        if scored["kind"] == "vaga" and not scored["extra"].get("reject_reason"):
            learning = preferences.adjustment(scored)
            if learning["adjust"]:
                scored["match_score"] = max(0, min(99, scored["match_score"] + learning["adjust"]))
                scored["extra"]["learning"] = learning
        return scored, relevant

    def send_digest_if_due(self, now: datetime | None = None) -> bool:
        """Once a day, from the configured hour on, send the best undecided jobs in one message."""
        now = now or datetime.now()
        today = now.date().isoformat()
        if (
            self.cfg.notify_mode != "digest"
            or not self.notifier.enabled
            or now.hour < self.cfg.digest_hour
            or self.db.get_state("last_digest") == today
        ):
            return False
        pending = self.db.list_opportunities(status="NEW", limit=100_000)
        pending.sort(key=lambda opp: -opp["match_score"])
        if pending:
            if not self.notifier.send_digest(pending[:10], len(pending)):
                return False
            for opp in pending[:10]:
                self.db.update_status(opp["id"], "NOTIFIED", expected="NEW")
        self.db.set_state("last_digest", today)
        return bool(pending)

    @staticmethod
    def _rejection_label(scored: dict[str, Any]) -> str:
        reason = scored["extra"].get("reject_reason") or "Fora da região ou score baixo"
        return reason.split(" (")[0]

    def refilter_pending(self) -> dict[str, Any]:
        """Re-evaluate undecided items with the current rules; misfits become FILTERED, never deleted."""
        master_resume = self._load_master_resume()
        known = self._known_jobs()
        preferences = self._preferences(known)
        # Decided jobs count too: a pending copy of a job already applied to must disappear.
        kept_jobs = [opp for opp in known if opp["status"] not in ("NEW", "NOTIFIED")]
        kept = 0
        rejected: Counter[str] = Counter()
        for opp in sorted(self.db.list_opportunities(limit=100_000), key=lambda item: item["id"]):
            if opp["kind"] != "vaga" or opp["status"] not in ("NEW", "NOTIFIED", "FILTERED"):
                continue
            raw = RawOpportunity(**{f.name: opp[f.name] for f in fields(RawOpportunity)})
            scored, relevant = self._evaluate(raw, master_resume, preferences)
            original = None
            if relevant:
                original = find_duplicate(opp, kept_jobs)
                if original:
                    rejected["Repetida em outro site"] += 1
                else:
                    kept_jobs.append(opp)
                    kept += 1
                status = "NEW" if opp["status"] == "FILTERED" else opp["status"]
            else:
                rejected[self._rejection_label(scored)] += 1
                status = "FILTERED"
            updated = self.db.update_evaluation(opp["id"], scored, status, expected=opp["status"])
            if original and updated:
                self.db.mark_duplicate(opp["id"], original["id"])
        return {"kept": kept, "filtered": sum(rejected.values()), "rejected": dict(rejected.most_common())}

    def approve_opportunity(self, opp_id: int) -> dict[str, Any]:
        """Handle 1-click user approval: tailor CV + apply (vaga) or save .ics/gaps (concurso)."""
        with self._approving_lock:
            if opp_id in self._approving:
                return {"ok": False, "message": f"A oportunidade #{opp_id} já está sendo processada."}
            # Read inside the lock: a status read earlier could hide an approval that just finished.
            opp = self.db.get_opportunity(opp_id)
            refusal = self._approval_refusal(opp, opp_id)
            if refusal:
                return {"ok": False, "message": refusal}
            self._approving.add(opp_id)
        try:
            return self._process_approval(opp)
        finally:
            with self._approving_lock:
                self._approving.discard(opp_id)

    @staticmethod
    def _approval_refusal(opp: dict[str, Any] | None, opp_id: int) -> str | None:
        if not opp:
            return f"Oportunidade #{opp_id} não encontrada."
        if opp["status"] == "DUPLICATE":
            return f"A vaga #{opp_id} é repetida: use a #{opp['duplicate_of']}."
        if opp["status"] in ACTIVE:
            return f"A candidatura #{opp_id} já está em andamento."
        if opp["status"] == APPLIED:
            return f"Você já se candidatou à vaga #{opp_id}."
        if opp["status"] == UNCONFIRMED:
            return f"A vaga #{opp_id} pode já ter sido enviada. Confira no portal e marque como enviada ou reabra."
        return None

    def _process_approval(self, opp: dict[str, Any]) -> dict[str, Any]:
        opp_id = opp["id"]
        self.db.update_status(opp_id, "APPROVED")
        master_resume = self._load_master_resume()

        if opp["kind"] == "concurso":
            result = handle_concurso_approval(opp, master_resume, self.db, self.cfg)
            self.notifier.send_status_message(
                f"🏛️ <b>Concurso #{opp_id} salvo no Radar!</b>\n{html.escape(result['notes'])}"
            )
            return {"ok": True, "message": result["notes"], **result}

        result = handle_job_approval(opp, master_resume, self.db, self.cfg, self.vault, self.worker)
        self.notifier.send_status_message(
            f"📄 <b>Vaga #{opp_id} ({result['status']})</b>\n{html.escape(result['notes'])}"
        )
        return {"ok": True, "message": result["notes"], **result}

    def continue_application(self, opp_id: int) -> dict[str, Any]:
        """The user finished their part in the browser window."""
        if self.worker.resume(opp_id):
            return {"ok": True, "message": f"Continuando a candidatura #{opp_id}."}
        return {"ok": False, "message": f"A candidatura #{opp_id} não está em andamento."}

    def cancel_application(self, opp_id: int) -> dict[str, Any]:
        if self.worker.cancel(opp_id):
            return {"ok": True, "message": f"Cancelando a candidatura #{opp_id}."}
        return {"ok": False, "message": f"A candidatura #{opp_id} não está em andamento."}

    def _settle_by_user(self, opp_id: int, status: str, note: str) -> dict[str, Any]:
        opp = self.db.get_opportunity(opp_id)
        if not opp or opp["kind"] != "vaga":
            return {"ok": False, "message": f"Vaga #{opp_id} não encontrada."}
        if opp["status"] in ACTIVE or opp_id in self._approving:
            return {"ok": False, "message": f"A candidatura #{opp_id} ainda está em andamento."}
        self.db.log_application(opp_id, opp["source"], self.cfg.apply_mode, status, note)
        self.db.update_status(opp_id, status)
        return {"ok": True, "message": f"Vaga #{opp_id}: {note}"}

    def mark_applied(self, opp_id: int) -> dict[str, Any]:
        return self._settle_by_user(opp_id, APPLIED, "Marcada por você como enviada.")

    def set_stage(self, opp_id: int, stage: str) -> dict[str, Any]:
        """Track what happened after applying. Reaching the interview also prepares the questions."""
        opp = self.db.get_opportunity(opp_id)
        if stage not in STAGES:
            return {"ok": False, "message": "Etapa inválida."}
        if not opp or opp["status"] != APPLIED:
            return {"ok": False, "message": f"A vaga #{opp_id} ainda não consta como enviada."}
        self.db.set_stage(opp_id, stage)
        if stage == "entrevista" and "interview" not in opp["documents"]:
            self.prepare_interview(opp_id)
            return {"ok": True, "message": f"Vaga #{opp_id} em entrevista. Preparei as perguntas prováveis."}
        return {"ok": True, "message": f"Vaga #{opp_id}: {stage}."}

    def prepare_interview(self, opp_id: int) -> dict[str, Any]:
        opp = self.db.get_opportunity(opp_id)
        if not opp or opp["kind"] != "vaga":
            return {"ok": False, "message": f"Vaga #{opp_id} não encontrada."}
        path = job_output_dir(self.cfg, opp) / "perguntas_entrevista.md"
        path.write_text(build_interview_prep(self._load_master_resume(), opp), encoding="utf-8")
        self.db.add_document(opp_id, "interview", str(path))
        return {"ok": True, "message": f"Perguntas de entrevista da vaga #{opp_id} prontas."}

    def reopen(self, opp_id: int) -> dict[str, Any]:
        return self._settle_by_user(opp_id, PAUSED, "Reaberta por você: pode aprovar de novo.")

    def ignore_opportunity(self, opp_id: int) -> dict[str, Any]:
        """Mark opportunity as ignored so it will never be re-notified."""
        opp = self.db.get_opportunity(opp_id)
        if not opp:
            return {"ok": False, "message": f"Oportunidade #{opp_id} não encontrada."}
        if opp["status"] in ACTIVE or opp_id in self._approving:
            return {"ok": False, "message": f"A candidatura #{opp_id} está em andamento. Cancele antes."}
        if opp["status"] in (APPLIED, UNCONFIRMED):
            # Ignoring would let an old button approve, and send, the same job again.
            return {"ok": False, "message": f"A vaga #{opp_id} já foi enviada ou pode ter sido."}
        self.db.update_status(opp_id, "IGNORED")
        return {"ok": True, "message": f"Oportunidade #{opp_id} ignorada."}

    def poll_telegram_once(self) -> int:
        """Process any pending 1-click Telegram button callbacks."""
        return self.notifier.poll_callbacks_once(
            on_approve=lambda oid: self.approve_opportunity(oid)["message"],
            on_ignore=lambda oid: self.ignore_opportunity(oid)["message"],
            on_continue=lambda oid: self.continue_application(oid)["message"],
            on_cancel=lambda oid: self.cancel_application(oid)["message"],
        )
