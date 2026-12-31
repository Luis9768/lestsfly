"""Hybrid opportunity classifier, word-boundary regional/banking scorer, and ATS keyword analyzer."""

from __future__ import annotations

import json
import re
from typing import Any

import requests

from app.ai.job_filter import is_entry_level, normalize_title, rejection_reason
from app.ai.job_safety import assess_risk
from app.collectors.base import RawOpportunity
from app.config import AppConfig

CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("QA / Testes", ("qa", "quality assurance", "testes", "teste de software", "playwright", "selenium", "cypress", "istqb", "monitoria")),
    ("Cloud / Infra", ("cloud", "aws", "azure", "gcp", "linux", "ubuntu", "docker", "kubernetes", "devops", "iam", "redes", "infraestrutura")),
    ("Suporte / Help Desk", ("help desk", "helpdesk", "service desk", "suporte técnico", "suporte ti", "suporte a usuários", "field service", "troubleshooting")),
    ("Dados / BI", ("dados", "sql", "postgresql", "sql server", "mysql", "power bi", "etl", "data engineer", "analytics")),
    ("Segurança", ("segurança da informação", "cybersecurity", "cibersegurança", "soc", "lgpd", "siem", "pentest", "appsec")),
    ("Desenvolvimento", ("desenvolvedor", "developer", "full stack", "fullstack", "back-end", "backend", "front-end", "frontend", "software engineer", "engenheiro de software", "programador", "java", "spring", "c#", ".net", "typescript", "next.js", "react", "node.js")),
]

RESUME_SKILLS_VOCAB = [
    "Java", "Spring Boot", "C#", ".NET", "ASP.NET", "TypeScript", "JavaScript",
    "Node.js", "Express", "Next.js", "React", "React Native", "PostgreSQL",
    "SQL Server", "MySQL", "SQLite", "Redis", "Prisma", "Docker", "AWS", "EC2",
    "IAM", "Linux", "Ubuntu", "Windows", "Playwright", "QA", "ISTQB", "n8n",
    "Git", "REST", "JWT", "RBAC", "Scrum", "Kanban", "Suporte", "Excel", "Clean Code",
]

EXTRA_TECH_TERMS = (
    "Kubernetes", "Python", "Terraform", "Kafka", "Angular", "Go", "Oracle",
    "Azure", "GCP", "Microsserviços", "CI/CD", "LGPD", "Open Finance", "PIX",
    "ITIL", "COBIT", "Grafana", "RabbitMQ", "TDD",
)

BANKING_REGEX = re.compile(
    r"\b(banco(?!\s+de\s+(?:dados|talentos|horas))|banc[aá]ri[oa]s?|ita[uú]|bradesco|santander|nubank|btg|banco\s+pan|"
    r"safra|c6\s+bank|banco\s+inter|pagbank|picpay|creditas|stone|caixa\s+econ[oô]mica|"
    r"banco\s+do\s+brasil|bndes|banco\s+central|bacen|fintech|open\s+finance|pix|meios\s+de\s+pagamento)\b",
    re.IGNORECASE,
)

CORE_ABC_REGEX = re.compile(
    r"\b(diadema|s[aã]o\s+bernardo(?:\s+do\s+campo)?|santo\s+andr[eé]|"
    r"s[aã]o\s+caetano(?:\s+do\s+sul)?|mau[aá]|grande\s+abc|abc\s+paulista)\b",
    re.IGNORECASE,
)

CAPITAL_SP = {"sao paulo", "grande sao paulo", "grande sp", "sp"}
STATE_SP_REGEX = re.compile(r"\b(sao paulo|sp)\b")

SALARY_REGEX = re.compile(
    r"R\$\s*[\d\.]+(?:,\d{2})?(?:\s*(?:a|até|-)\s*R\$\s*[\d\.]+(?:,\d{2})?)?",
    re.IGNORECASE,
)


def _has_whole_token(text: str, token: str) -> bool:
    escaped = re.escape(token)
    # Allow C# and .NET punctuation cleanly without requiring \b before '.' or after '#'
    prefix = r"(?<!\w)"
    suffix = r"(?!\w)"
    return bool(re.search(f"{prefix}{escaped}{suffix}", text, re.IGNORECASE))


def _detect_category(kind: str, text_lower: str) -> str:
    if kind == "concurso":
        return "Concurso TI"
    for category, keywords in CATEGORY_RULES:
        if any(_has_whole_token(text_lower, kw) for kw in keywords):
            return category
    return "TI Geral"


def _detect_is_bank(company: str, title: str, description: str, cfg: AppConfig) -> bool:
    haystack = f"{company} {title} {description}"
    if BANKING_REGEX.search(haystack):
        return True
    extra_inst = cfg.targets.get("banking_sector", {}).get("target_institutions", [])
    return any(_has_whole_token(haystack, inst) for inst in extra_inst)


def _extract_salary(salary_text: str, description: str) -> str:
    if salary_text and salary_text.lower() not in ("não informado", "consultar edital"):
        return salary_text
    match = SALARY_REGEX.search(description)
    if match:
        return match.group(0)
    return salary_text or "Não informado"


FULLY_REMOTE_REGEX = re.compile(
    r"\b(100 (remot\w+|home office)|(totalmente|integralmente) remot\w+|vaga remota|(trabalho|modelo|modalidade) remot\w+)\b"
)
HYBRID_REGEX = re.compile(r"\b(hibrid\w+|hybrid)\b")


def _is_remote(opp: RawOpportunity) -> bool:
    """Home office from anywhere. "Híbrido com home office" still requires going to the office."""
    if opp.modality == "Remoto":
        return True
    headline = normalize_title(f"{opp.title} {opp.location}")
    if opp.modality == "Híbrido" or HYBRID_REGEX.search(headline):
        return False
    if re.search(r"\b(home office|remoto|remota|remote)\b", headline):
        return True
    body = normalize_title(opp.description.replace("%", " "))
    return bool(FULLY_REMOTE_REGEX.search(body)) and not HYBRID_REGEX.search(body)


def _location_tier(location: str, remote: bool) -> str:
    """Rank by the job's own city; "Campinas - São Paulo" is the state, not the capital."""
    if CORE_ABC_REGEX.search(location):
        return "core_abc"
    # Greenhouse lists several places as "Cidade, Estado, País; Cidade, Estado, País".
    places = [re.split(r"\s+-\s+|[,/|]", place)[0] for place in location.split(";")]
    if any(normalize_title(city) in CAPITAL_SP for city in places):
        return "core_sp"
    if remote:
        return "remote"
    if normalize_title(location) in ("brasil", "brazil", "nacional"):
        return "national"
    if STATE_SP_REGEX.search(normalize_title(location)):
        return "sp_state"
    return "other"


def _call_llm_summary(opp: RawOpportunity, cfg: AppConfig) -> dict[str, Any] | None:
    prompt = (
        "Analise a oportunidade de TI abaixo e responda APENAS em JSON válido com as chaves: "
        '{"category": string, "summary": string (2 a 3 linhas objetivas em português), '
        '"salary_text": string, "modality": "Presencial"|"Híbrido"|"Remoto"}.\n'
        f"Tipo: {opp.kind}\nTítulo: {opp.title}\nEmpresa/Órgão: {opp.company_or_org}\n"
        f"Local: {opp.location}\nTexto: {opp.description[:1800]}"
    )

    if cfg.gemini_api_key:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{cfg.llm_model}"
            ":generateContent"
        )
        try:
            resp = requests.post(
                url,
                headers={"x-goog-api-key": cfg.gemini_api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                },
                timeout=12,
            )
            if resp.ok:
                text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                return json.loads(text)
        except Exception:
            return None

    if cfg.openai_api_key:
        try:
            resp = requests.post(
                f"{cfg.openai_base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {cfg.openai_api_key}"},
                json={
                    "model": cfg.llm_model if "gpt" in cfg.llm_model else "gpt-4o-mini",
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                },
                timeout=12,
            )
            if resp.ok:
                text = resp.json()["choices"][0]["message"]["content"]
                return json.loads(text)
        except Exception:
            return None

    return None


def classify_and_score(
    opp: RawOpportunity, master_resume: dict[str, Any], cfg: AppConfig
) -> dict[str, Any]:
    """Classify, summarize, and score an opportunity against the candidate's profile and regional rules."""
    combined = f"{opp.title} {opp.company_or_org} {opp.location} {opp.description}"
    combined_lower = combined.lower()

    reject = None if opp.kind == "concurso" else rejection_reason(opp.title, opp.description, cfg.targets)
    risk = (
        {"level": "ok", "reasons": []}
        if opp.kind == "concurso"
        else assess_risk(opp.title, opp.company_or_org, opp.description, opp.raw_url)
    )
    category = _detect_category(opp.kind, opp.title.lower())
    if category == "TI Geral":
        category = _detect_category(opp.kind, combined_lower)
    is_bank = _detect_is_bank(opp.company_or_org, opp.title, opp.description, cfg)
    salary_text = _extract_salary(opp.salary_text, opp.description)
    remote = opp.kind == "vaga" and _is_remote(opp)
    loc_tier = _location_tier(opp.location, remote)

    matching = [skill for skill in RESUME_SKILLS_VOCAB if _has_whole_token(combined, skill)]
    missing = [tok for tok in EXTRA_TECH_TERMS if _has_whole_token(combined, tok) and tok not in matching]

    score = 35
    score += min(34, len(matching) * 6)
    if loc_tier == "core_abc":
        score += 20
    elif loc_tier in ("core_sp", "remote"):
        score += 14
    elif loc_tier in ("national", "sp_state"):
        score += 8
    if is_bank:
        score += int(cfg.targets.get("banking_sector", {}).get("priority_bonus_points", 15))
    if opp.kind == "concurso" and _has_whole_token(combined, "ti"):
        score += 12
    if opp.kind == "vaga" and not reject:
        # The title already proves an IT role; portals such as InfoJobs give no description to score.
        score += 12
        if is_entry_level(opp.title):
            score += 14
    if reject:
        score = min(score, 25)

    score = max(0, min(99, score))
    modality = "Remoto" if remote else opp.modality
    summary = ""

    # Pre-LLM gate: invoke LLM only when opportunity passes minimum relevance threshold
    if not reject and score >= 55:
        llm_data = _call_llm_summary(opp, cfg)
        if isinstance(llm_data, dict):
            llm_data = {key: value for key, value in llm_data.items() if isinstance(value, str)}
            category = llm_data.get("category") or category
            summary = (llm_data.get("summary") or "").strip()
            modality = llm_data.get("modality") or modality
            if llm_data.get("salary_text") and salary_text in ("Não informado", "Consultar Edital"):
                salary_text = llm_data["salary_text"]

    if not summary:
        bank_note = " Destaque: setor bancário/financeiro." if is_bank else ""
        if opp.kind == "concurso":
            summary = (
                f"Edital público na área de {category} ({opp.location}). "
                f"Consulte prazos e conteúdo programático no link oficial.{bank_note}"
            )
        else:
            skills_txt = ", ".join(matching[:5]) if matching else "tecnologias de TI"
            summary = (
                f"Vaga de {category} na {opp.company_or_org} ({opp.location}, {modality}), "
                f"com aderência em {skills_txt}.{bank_note}"
            )

    return {
        "dedup_hash": opp.dedup_hash,
        "source": opp.source,
        "external_id": opp.external_id,
        "kind": opp.kind,
        "category": category,
        "title": opp.title,
        "company_or_org": opp.company_or_org,
        "location": opp.location,
        "modality": modality,
        "salary_text": salary_text,
        "is_bank": is_bank,
        "summary": summary,
        "description": opp.description,
        "match_score": score,
        "matching_skills": matching,
        "missing_skills": missing,
        "raw_url": opp.raw_url,
        "extra": {**opp.extra, "location_tier": loc_tier, "reject_reason": reject, "risk": risk},
    }


def is_relevant_opportunity(record: dict[str, Any], cfg: AppConfig) -> bool:
    """Apply the job filter plus the regional/banking score thresholds."""
    extra = record.get("extra", {})
    if extra.get("reject_reason"):
        return False

    loc_tier = extra.get("location_tier", "other")
    score = int(record.get("match_score", 0))
    if record.get("kind") == "concurso" and extra.get("it_role_confirmed") and loc_tier != "other":
        # Notices rarely describe technologies, so a confirmed IT role matters more than the score.
        return True
    if record.get("is_bank") and loc_tier not in ("other", "sp_state") and score >= 55:
        return True
    if loc_tier in ("core_abc", "core_sp", "remote"):
        return score >= int(cfg.targets.get("locations", {}).get("min_score_primary", 60))
    if loc_tier in ("national", "sp_state"):
        return score >= int(cfg.targets.get("locations", {}).get("min_score_secondary", 80))
    return False
