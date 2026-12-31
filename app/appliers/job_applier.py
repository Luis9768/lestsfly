"""Post-approval job workflow: custom ATS + Descriptive resume generation & safe platform dispatch."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.ai.cover_letter import build_cover_letter
from app.ai.job_safety import HIGH, assess_risk
from app.ai.resume_tailor import tailor_resume_for_opportunity
from app.appliers.apply_worker import QUEUED, ApplyWorker
from app.appliers.browser_applier import PAUSED
from app.config import AppConfig
from app.database import Database
from app.documents.renderer import candidate_file_prefix, export_docx, export_pdf_from_html, render_resume_html
from app.security.vault import LocalVault


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_")
    return cleaned[:40] or "vaga"


def job_output_dir(cfg: AppConfig, opp: dict[str, Any]) -> Path:
    out_dir = cfg.outputs_dir / "curriculos" / f"vaga_{opp['id']}_{_slugify(opp['title'])}"
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def handle_job_approval(
    opp: dict[str, Any],
    master_resume: dict[str, Any],
    db: Database,
    cfg: AppConfig,
    vault: LocalVault,
    worker: ApplyWorker,
) -> dict[str, Any]:
    """Generate tailored ATS and Descriptive resumes and prepare/dispatch platform application."""
    tailored = tailor_resume_for_opportunity(master_resume, opp, cfg)
    out_dir = job_output_dir(cfg, opp)
    letter_path = out_dir / "carta_apresentacao.txt"
    letter_path.write_text(build_cover_letter(tailored, opp), encoding="utf-8")
    db.add_document(opp["id"], "cover_letter", str(letter_path))

    generated: dict[str, dict[str, str]] = {}
    for mode, label in (("ats", "ATS"), ("descriptive", "Descritivo")):
        stem = f"{candidate_file_prefix(tailored)}_{label}_Vaga_{opp['id']}"
        html_str = render_resume_html(tailored, mode)
        pdf_path = export_pdf_from_html(html_str, out_dir / f"{stem}.pdf")
        docx_path = export_docx(tailored, mode, out_dir / f"{stem}.docx")
        db.save_resume_version(
            opportunity_id=opp["id"],
            mode=mode,
            pdf_path=str(pdf_path),
            docx_path=str(docx_path),
            tailored_data=tailored,
        )
        generated[mode] = {"pdf": str(pdf_path), "docx": str(docx_path)}

    # Save pre-fill bundle for semi-automatic or Playwright application
    prefill_path = out_dir / "prefill_candidatura.json"
    prefill_path.write_text(
        json.dumps(
            {
                "opportunity_id": opp["id"],
                "title": opp["title"],
                "company": opp["company_or_org"],
                "url": opp["raw_url"],
                "has_vault_login": vault.has_credentials(opp["source"]),
                "candidate": tailored["personal"],
                "ats_pdf": generated["ats"]["pdf"],
                "descriptive_pdf": generated["descriptive"]["pdf"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    result = {"generated": generated}
    risk = assess_risk(opp["title"], opp["company_or_org"], opp["description"], opp["raw_url"])
    if risk["level"] == HIGH:
        notes = "Vaga suspeita, não me candidatei: " + "; ".join(risk["reasons"])
    elif cfg.apply_mode == "dry_run":
        notes = "Currículos ATS e Descritivo gerados. Modo dry-run ativo: nada foi enviado."
    else:
        worker.enqueue(opp, Path(generated["ats"]["pdf"]).resolve(), tailored["personal"])
        return {
            **result,
            "status": QUEUED,
            "notes": "Currículo adaptado. O Chrome vai abrir e fazer a candidatura; aviso se precisar de você.",
        }
    db.log_application(opp["id"], opp["source"], cfg.apply_mode, PAUSED, notes)
    db.update_status(opp["id"], PAUSED)
    return {**result, "status": PAUSED, "notes": notes}
