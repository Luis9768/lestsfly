"""Recognise the same job published on more than one site."""

from __future__ import annotations

import re
from typing import Any

from app.ai.job_filter import normalize_title

_NOISE = {
    "vaga", "de", "da", "do", "em", "para", "e", "a", "o", "com", "pessoa", "hibrido", "hibrida", "remoto",
    "remota", "presencial", "sp", "clt", "pj",
}
_COMPANY_NOISE = {"sa", "s", "a", "ltda", "me", "eireli", "brasil", "brazil", "grupo", "vagas", "carreiras", "inc"}
_SYNONYMS = {
    "jr": "junior", "desenvolvedora": "desenvolvedor", "dev": "desenvolvedor", "developer": "desenvolvedor",
    "estagiario": "estagio", "estagiaria": "estagio", "programador": "desenvolvedor", "tecnica": "tecnico",
    "backend": "back end", "frontend": "front end", "fullstack": "full stack",
}
_ANYWHERE = {"brasil", "brazil", "remoto", "remote", "nacional", ""}


def _title_key(title: str) -> set[str]:
    words = " ".join(_SYNONYMS.get(w, w) for w in normalize_title(title).split())
    # Job codes such as "22731-Analista" differ between sites.
    return {w for w in words.split() if w not in _NOISE and not re.fullmatch(r"\d{4,}", w)}


def _company_key(company: str) -> str:
    if re.search(r"empresa via|confidencial", company.lower()):
        return ""
    return " ".join(w for w in re.sub(r"[.+#]", " ", normalize_title(company)).split() if w not in _COMPANY_NOISE)


def _city(location: str) -> str:
    return normalize_title(re.split(r"\s+-\s+|[,/;|]", location)[0])


def is_same_job(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Conservative: without a known, equal company the jobs stay separate."""
    company = _company_key(a["company_or_org"])
    if not company or company != _company_key(b["company_or_org"]):
        return False
    city_a, city_b = _city(a["location"]), _city(b["location"])
    if city_a != city_b and not {city_a, city_b} & _ANYWHERE:
        return False
    title_a, title_b = _title_key(a["title"]), _title_key(b["title"])
    return bool(title_a) and title_a == title_b


def find_duplicate(job: dict[str, Any], known: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((other for other in known if is_same_job(job, other)), None)
