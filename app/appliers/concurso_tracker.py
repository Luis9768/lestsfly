"""Post-approval tracker for IT Public Exams (Concursos Públicos): .ics reminders + study gaps."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.config import AppConfig
from app.database import Database

SYLLABUS_TOPICS = [
    ("Java / Spring Boot", ("java", "spring", "orientação a objetos", "poo")),
    ("C# / .NET", ("c#", ".net", "asp.net")),
    ("Desenvolvimento Web / TypeScript", ("javascript", "typescript", "html", "css", "react", "next", "web")),
    ("Banco de Dados / SQL", ("sql", "postgresql", "sql server", "mysql", "modelagem", "sgbd")),
    ("Redes / Linux / Cloud AWS", ("redes", "tcp/ip", "linux", "cloud", "nuvem", "aws", "docker")),
    ("Engenharia de Software & Testes (QA)", ("engenharia de software", "scrum", "kanban", "testes", "qa", "requisitos")),
    ("Segurança da Informação & LGPD", ("segurança", "lgpd", "criptografia", "autenticação", "iam")),
    ("Governança de TI (COBIT / ITIL)", ("cobit", "itil", "pmbok", "governança")),
    ("Português / Raciocínio Lógico / Legislação", ("português", "raciocínio lógico", "legislação", "constitucional", "administrativo")),
]


def _parse_br_date(text: str) -> datetime | None:
    m = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", text)
    if not m:
        return None
    try:
        return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), 9, 0, tzinfo=timezone.utc)
    except ValueError:
        return None


def _build_ics(title: str, url: str, location: str, event_dt: datetime) -> str:
    dt_start = event_dt.strftime("%Y%m%dT%H%M%SZ")
    dt_end = (event_dt + timedelta(hours=1)).strftime("%Y%m%dT%H%M%SZ")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_summary, location, url = (" ".join(v.split()).replace(",", " ") for v in (title, location, url))
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//AdaptadorCurriculos//RadarConcursosTI//PT",
            "BEGIN:VEVENT",
            f"UID:concurso-{dt_start}-{abs(hash(url))}@radar.local",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{dt_start}",
            f"DTEND:{dt_end}",
            f"SUMMARY:Edital TI - {safe_summary}",
            f"LOCATION:{location}",
            f"DESCRIPTION:Edital aprovado no Radar TI. Link oficial: {url}",
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "DESCRIPTION:Lembrete de Concurso TI (7 dias antes)",
            "TRIGGER:-P7D",
            "END:VALARM",
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "DESCRIPTION:Lembrete de Concurso TI (24 horas antes)",
            "TRIGGER:-PT24H",
            "END:VALARM",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )


def handle_concurso_approval(
    opp: dict[str, Any], master_resume: dict[str, Any], db: Database, cfg: AppConfig
) -> dict[str, Any]:
    """Generate .ics calendar reminder and map IT syllabus topics against base profile."""
    out_dir = cfg.outputs_dir / "concursos" / f"concurso_{opp['id']}"
    out_dir.mkdir(parents=True, exist_ok=True)

    event_dt = _parse_br_date(opp["description"]) or (datetime.now(timezone.utc) + timedelta(days=7))
    ics_path = out_dir / "edital_lembrete.ics"
    ics_path.write_text(_build_ics(opp["title"], opp["raw_url"], opp["location"], event_dt), encoding="utf-8")

    resume_blob = str(master_resume).lower()
    text_lower = f"{opp['title']} {opp['description']}".lower()
    strong_topics: list[str] = []
    review_topics: list[str] = []
    for label, terms in SYLLABUS_TOPICS:
        if any(t in text_lower for t in terms) or "ti" in text_lower:
            if any(t in resume_blob for t in terms):
                strong_topics.append(label)
            else:
                review_topics.append(label)

    notes = (
        f"Edital salvo no Radar. Base forte: {', '.join(strong_topics[:4]) or 'Base técnica TI'}. "
        f"Revisar: {', '.join(review_topics[:4]) or 'Conteúdo específico do edital'}."
    )
    db.log_application(
        opportunity_id=opp["id"],
        platform=opp["source"],
        apply_mode="concurso_radar",
        status="SAVED_RADAR",
        notes=notes,
        ics_path=str(ics_path),
    )
    db.update_status(opp["id"], "SAVED_RADAR")
    return {"status": "SAVED_RADAR", "ics_path": str(ics_path), "notes": notes}
