"""Collectors for public job APIs and bank/fintech career boards (Gupy portal, Greenhouse, Remotive)."""

from __future__ import annotations

import json
import re
from typing import Any

from app.collectors.base import RawOpportunity, clean_html_text, safe_get_json, safe_get_text

GUPY_PORTAL_SEARCH = "https://portal.gupy.io/job-search/term={term}"
GREENHOUSE_BOARDS = {
    "Nubank": "https://boards-api.greenhouse.io/v1/boards/nubank/jobs",
    "Stone": "https://boards-api.greenhouse.io/v1/boards/stone/jobs",
}
REMOTIVE_API_URL = "https://remotive.com/api/remote-jobs"

DEFAULT_TERMS = ["desenvolvedor junior", "estagio ti", "suporte ti", "qa junior"]


def _infer_modality(is_remote: bool, workplace_type: str | None) -> str:
    wp = (workplace_type or "").lower()
    if "hybrid" in wp or "híbrido" in wp:
        return "Híbrido"
    if is_remote or "remote" in wp or "remoto" in wp:
        return "Remoto"
    return "Presencial"


def collect_gupy_jobs(targets: dict[str, Any]) -> tuple[list[RawOpportunity], list[str]]:
    """Extract live jobs from Gupy's portal Next.js payload across IT and banking queries."""
    items: list[RawOpportunity] = []
    errors: list[str] = []
    seen_ids: set[str] = set()

    for term in targets.get("search_terms") or DEFAULT_TERMS:
        url = GUPY_PORTAL_SEARCH.format(term=term.replace(" ", "%20"))
        html_text, err = safe_get_text(url, timeout=12)
        if err or not html_text:
            errors.append(f"Gupy({term}): {err}")
            continue

        match = re.search(
            r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>',
            html_text,
            flags=re.DOTALL,
        )
        if not match:
            continue
        try:
            payload = json.loads(match.group(1))
            jobs = payload["props"]["pageProps"]["initialJobList"]["data"]
        except Exception as exc:
            errors.append(f"Gupy parse({term}): {exc}")
            continue

        for job in jobs:
            job_id = str(job.get("id", ""))
            if not job_id or job_id in seen_ids:
                continue
            seen_ids.add(job_id)

            city = (job.get("city") or "").strip()
            state = (job.get("state") or "").strip()
            location = f"{city} - {state}".strip(" -") or "Brasil"
            items.append(
                RawOpportunity(
                    source="gupy",
                    external_id=job_id,
                    kind="vaga",
                    title=(job.get("name") or "").strip(),
                    company_or_org=(job.get("careerPageName") or "Empresa via Gupy").strip(),
                    location=location,
                    modality=_infer_modality(bool(job.get("isRemoteWork")), job.get("workplaceType")),
                    salary_text="Não informado",
                    description=clean_html_text(job.get("description") or ""),
                    raw_url=job.get("jobUrl") or url,
                    extra={"published_at": job.get("publishedDate"), "query": term},
                )
            )
    return items, errors


def collect_greenhouse_banks() -> tuple[list[RawOpportunity], list[str]]:
    """Fetch open IT positions from public Greenhouse career boards of banks/fintechs."""
    items: list[RawOpportunity] = []
    errors: list[str] = []

    for company, url in GREENHOUSE_BOARDS.items():
        data, err = safe_get_json(url, params={"content": "true"})
        if err or not isinstance(data, dict):
            if err:
                errors.append(f"Greenhouse({company}): {err}")
            continue
        for job in data.get("jobs", []):
            title = (job.get("title") or "").strip()
            location = (job.get("location", {}).get("name") or "Brasil").strip()
            loc_lower = location.lower()
            if not any(loc in loc_lower for loc in ("brazil", "brasil", "são paulo", "sao paulo", "remote")):
                continue

            modality = "Remoto" if "remote" in loc_lower else "Híbrido"
            items.append(
                RawOpportunity(
                    source="greenhouse_bank",
                    external_id=str(job.get("id", "")),
                    kind="vaga",
                    title=title,
                    company_or_org=company,
                    location=location,
                    modality=modality,
                    salary_text="Não informado",
                    description=clean_html_text(job.get("content") or ""),
                    raw_url=job.get("absolute_url") or "",
                    extra={"updated_at": job.get("updated_at")},
                )
            )
    return items, errors


def collect_remotive_it() -> tuple[list[RawOpportunity], list[str]]:
    """Fetch remote software-dev roles open to Brazil/LATAM/Worldwide."""
    items: list[RawOpportunity] = []
    data, err = safe_get_json(REMOTIVE_API_URL, params={"category": "software-dev", "limit": 20})
    if err:
        return items, [f"Remotive: {err}"]

    for job in data.get("jobs", []):
        loc = (job.get("candidate_required_location") or "").strip()
        loc_lower = loc.lower()
        if loc_lower and not any(
            ok in loc_lower for ok in ("worldwide", "latam", "latin america", "brazil", "brasil", "anywhere")
        ):
            continue
        items.append(
            RawOpportunity(
                source="remotive",
                external_id=str(job.get("id", "")),
                kind="vaga",
                title=(job.get("title") or "").strip(),
                company_or_org=(job.get("company_name") or "").strip(),
                location=loc or "Remoto",
                modality="Remoto",
                salary_text=(job.get("salary") or "Não informado").strip() or "Não informado",
                description=clean_html_text(job.get("description") or ""),
                raw_url=job.get("url") or "",
                extra={"tags": job.get("tags", [])},
            )
        )
    return items, []


def collect_all_aggregators(targets: dict[str, Any]) -> tuple[list[RawOpportunity], list[str]]:
    """Run all API/board job collectors safely."""
    all_items: list[RawOpportunity] = []
    all_errors: list[str] = []
    for fn in (lambda: collect_gupy_jobs(targets), collect_greenhouse_banks, collect_remotive_it):
        batch, errs = fn()
        all_items.extend(batch)
        all_errors.extend(errs)
    return all_items, all_errors
