"""Collectors for Vagas.com.br, InfoJobs, LinkedIn public guest search, and Indeed."""

from __future__ import annotations

import re
import unicodedata
import urllib.parse
from datetime import datetime
from html import unescape
from typing import Any

from bs4 import BeautifulSoup, Tag

from app.collectors.base import (
    RawOpportunity,
    clean_html_text,
    load_search_terms,
    polite_get_text,
    polite_pause,
)

LINKEDIN_GUEST_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LINKEDIN_LOCATION = "São Paulo, Brazil"
LINKEDIN_TERMS_PER_RUN = 3
VAGAS_BASE_URL = "https://www.vagas.com.br"
INFOJOBS_BASE_URL = "https://www.infojobs.com.br"
REMOTE_TERMS = ("desenvolvedor home office", "suporte ti home office", "qa home office")
ABC_CITIES = ("Diadema", "São Bernardo do Campo", "Santo André")

_CHALLENGE_REGEX = re.compile(r"captcha|cloudflare|security check|just a moment", re.IGNORECASE)


def _slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")


def _text(node: Tag | None) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)) if node else ""


def _own_text(node: Tag | None) -> str:
    """Text directly inside the node, without child elements such as tooltips and hidden spans."""
    if not node:
        return ""
    return re.sub(r"\s+", " ", " ".join(node.find_all(string=True, recursive=False))).strip()


def _modality(text: str) -> str:
    lowered = text.lower()
    if "híbrid" in lowered:
        return "Híbrido"
    if re.search(r"\b(remot[oa]|home[ -]office)\b", lowered):
        return "Remoto"
    return "Presencial"


def _parse_vagas_com_br(html_text: str) -> list[RawOpportunity]:
    items: list[RawOpportunity] = []
    for card in BeautifulSoup(html_text, "html.parser").select("li.vaga"):
        link = card.select_one("a.link-detalhes-vaga[data-id-vaga][href]")
        if not link:
            continue
        title = str(link.get("title") or "").strip() or _text(link)
        location = _own_text(card.select_one(".vaga-local"))
        level = _text(card.select_one(".nivelVaga"))
        details = _text(card.select_one(".detalhes"))
        items.append(
            RawOpportunity(
                source="vagas_com_br",
                external_id=str(link["data-id-vaga"]),
                kind="vaga",
                title=title,
                company_or_org=_text(card.select_one(".emprVaga")) or "Empresa via Vagas.com.br",
                location=location.replace(" / ", " - ") or "Não informado",
                modality=_modality(f"{title} {location} {details}"),
                salary_text="Não informado",
                description=(f"Nível: {level}. " if level else "") + (details or title),
                raw_url=urllib.parse.urljoin(VAGAS_BASE_URL, str(link["href"])),
                extra={"level": level},
            )
        )
    return items


def _parse_infojobs(html_text: str) -> list[RawOpportunity]:
    items: list[RawOpportunity] = []
    for card in BeautifulSoup(html_text, "html.parser").select(".js_cardLink[data-id]"):
        title = _text(card.select_one(".js_vacancyTitle"))
        href = str(card.get("data-href") or "")
        if not title or not href:
            continue
        # Each fact (salary, experience, education, modality) sits beside its own icon.
        facts: dict[str, str] = {}
        for icon in card.select("svg.icon"):
            name = next((c[5:] for c in icon.get("class", []) if c.startswith("icon-") and "size" not in c), "")
            facts.setdefault(name, _text(icon.parent))

        distance = card.select_one(".js_divUserVagaDistance")
        location_node = distance.parent if distance else card.select_one("div.mb-8:not(.d-inline-flex)")
        location = _own_text(location_node).strip(" ,") or "Não informado"
        # Direct child only: the rating beside the company name also uses the text-body class.
        company = _text(card.select_one(".align-items-baseline > div.text-body"))
        workplace = " ".join(facts.get(icon, "") for icon in ("buildings", "house-and-building", "user-home"))
        summaries = card.find_all("div", class_="text-medium", recursive=False)
        details = [facts.get("suitcase", ""), facts.get("graduate-hat", ""), _text(summaries[-1]) if summaries else ""]
        items.append(
            RawOpportunity(
                source="infojobs",
                external_id=str(card["data-id"]),
                kind="vaga",
                title=title,
                company_or_org=company or "Empresa via InfoJobs",
                location=location,
                modality=_modality(workplace),
                salary_text=facts.get("money") or "Não informado",
                description=". ".join(d for d in details if d) or title,
                raw_url=urllib.parse.urljoin(INFOJOBS_BASE_URL, href),
                # The PcD badge only says such candidates are welcome, not that the job is exclusive.
                extra={"accepts_pcd": "disability" in facts},
            )
        )
    return items


def _collect_pages(name: str, urls: list[str], parse) -> tuple[list[RawOpportunity], list[str]]:
    """Fetch search pages one by one, merging repeated jobs and stopping when the site refuses."""
    items: dict[str, RawOpportunity] = {}
    errors: list[str] = []
    for idx, url in enumerate(urls):
        if idx:
            polite_pause()
        text, err, refused = polite_get_text(url, timeout=15)
        if err:
            errors.append(f"{name}: {err}" + (" — busca interrompida neste ciclo" if refused else ""))
            if refused:
                break
            continue
        found = parse(text or "")
        if not found and _CHALLENGE_REGEX.search(text or ""):
            errors.append(f"{name}: o site pediu verificação anti-robô — busca interrompida neste ciclo")
            break
        for opp in found:
            items.setdefault(opp.external_id, opp)
    return list(items.values()), errors


def collect_vagas_com_br(targets: dict[str, Any] | None = None) -> tuple[list[RawOpportunity], list[str]]:
    """Scrape Vagas.com.br public listings: every search term in São Paulo, plus IT in the ABC cities."""
    searches = [(term, "São Paulo") for term in load_search_terms(targets)]
    searches += [("ti", city) for city in ABC_CITIES]
    urls = [
        f"{VAGAS_BASE_URL}/vagas-de-{_slug(term)}-em-{_slug(city)}?ordenar_por=mais_recentes"
        for term, city in searches
    ]
    return _collect_pages("Vagas.com.br", urls, _parse_vagas_com_br)


def _extract_cards_linkedin(html_text: str) -> list[RawOpportunity]:
    cards: list[RawOpportunity] = []
    blocks = re.findall(r"<li[^>]*>(.*?)</li>", html_text, flags=re.DOTALL | re.IGNORECASE)
    for block in blocks:
        urn_match = re.search(r'data-entity-urn="urn:li:jobPosting:(\d+)"', block)
        link_match = re.search(r'href="(https://[^"]*linkedin\.com/jobs/view/[^"?]+)', block)
        title_match = re.search(r'<h3[^>]*class="[^"]*base-search-card__title[^"]*"[^>]*>(.*?)</h3>', block, re.DOTALL)
        company_match = re.search(r'<h4[^>]*class="[^"]*base-search-card__subtitle[^"]*"[^>]*>(.*?)</h4>', block, re.DOTALL)
        loc_match = re.search(r'<span[^>]*class="[^"]*job-search-card__location[^"]*"[^>]*>(.*?)</span>', block, re.DOTALL)

        if not (title_match and link_match):
            continue

        title = clean_html_text(title_match.group(1))
        company = clean_html_text(company_match.group(1)) if company_match else "Empresa via LinkedIn"
        location = clean_html_text(loc_match.group(1)) if loc_match else "Grande São Paulo"
        job_id = urn_match.group(1) if urn_match else link_match.group(1).rstrip("/").split("-")[-1]

        cards.append(
            RawOpportunity(
                source="linkedin",
                external_id=job_id,
                kind="vaga",
                title=title,
                company_or_org=company,
                location=location,
                modality=_modality(title),
                salary_text="Não informado",
                description=f"Vaga localizada no LinkedIn: {title} na {company} ({location}).",
                raw_url=unescape(link_match.group(1)),
            )
        )
    return cards


def collect_linkedin_public(targets: dict[str, Any] | None = None) -> tuple[list[RawOpportunity], list[str]]:
    """Query LinkedIn's public guest job cards with few requests: the terms rotate every hour."""
    items: dict[str, RawOpportunity] = {}
    errors: list[str] = []
    terms = load_search_terms(targets)
    start = int(datetime.now().timestamp() // 3600) * LINKEDIN_TERMS_PER_RUN
    chosen = list(dict.fromkeys(terms[(start + i) % len(terms)] for i in range(LINKEDIN_TERMS_PER_RUN)))

    for idx, term in enumerate(chosen):
        if idx:
            polite_pause()
            polite_pause()
        text, err, refused = polite_get_text(
            LINKEDIN_GUEST_URL,
            params={"keywords": term, "location": LINKEDIN_LOCATION, "f_TPR": "r86400", "start": 0},
        )
        if err:
            errors.append(f"LinkedIn({term}): {err}" + (" — busca interrompida neste ciclo" if refused else ""))
            if refused:
                break
            continue
        for card in _extract_cards_linkedin(text or ""):
            items.setdefault(card.external_id, card)
    return list(items.values()), errors


def collect_infojobs_public(targets: dict[str, Any] | None = None) -> tuple[list[RawOpportunity], list[str]]:
    """Query InfoJobs public listings: São Paulo, the ABC cities and home office nationwide."""
    searches = [(term, "São Paulo") for term in load_search_terms(targets)]
    searches += [("ti", city) for city in ABC_CITIES]
    urls = [
        f"{INFOJOBS_BASE_URL}/empregos-em-{_slug(city)},-sp.aspx?palabra={urllib.parse.quote_plus(term)}"
        for term, city in searches
    ]
    urls += [
        f"{INFOJOBS_BASE_URL}/empregos.aspx?palabra={urllib.parse.quote_plus(term)}" for term in REMOTE_TERMS
    ]
    return _collect_pages("InfoJobs", urls, _parse_infojobs)


def collect_indeed_public() -> tuple[list[RawOpportunity], list[str]]:
    """Try the public Indeed BR RSS once; a refusal is reported, never worked around."""
    text, err, refused = polite_get_text(
        "https://br.indeed.com/rss", params={"q": "desenvolvedor OR suporte OR QA", "l": "Diadema, SP"}, timeout=10
    )
    if refused:
        return [], [f"Indeed: {err}. O site não permite coleta automática, consulte pelo navegador."]
    if err:
        return [], [f"Indeed: {err}"]
    if not text or "<item>" not in text:
        return [], ["Indeed: o feed público não devolveu vagas, consulte pelo navegador."]

    items: list[RawOpportunity] = []
    for block in re.findall(r"<item>(.*?)</item>", text, flags=re.DOTALL):
        title_m = re.search(r"<title>(.*?)</title>", block, re.DOTALL)
        link_m = re.search(r"<link>(.*?)</link>", block, re.DOTALL)
        desc_m = re.search(r"<description>(.*?)</description>", block, re.DOTALL)
        if not (title_m and link_m):
            continue
        link = clean_html_text(link_m.group(1))
        items.append(
            RawOpportunity(
                source="indeed",
                external_id=link[-20:],
                kind="vaga",
                title=clean_html_text(title_m.group(1)),
                company_or_org="Empresa via Indeed",
                location="Diadema / São Paulo - SP",
                modality="Presencial",
                salary_text="Não informado",
                description=clean_html_text(desc_m.group(1)) if desc_m else "",
                raw_url=link,
            )
        )
    return items, []


def collect_all_portals(targets: dict[str, Any] | None = None) -> tuple[list[RawOpportunity], list[str]]:
    """Run Vagas.com.br, InfoJobs, LinkedIn, and Indeed collectors safely."""
    all_items: list[RawOpportunity] = []
    all_errors: list[str] = []
    collectors = (
        ("Vagas.com.br", lambda: collect_vagas_com_br(targets)),
        ("InfoJobs", lambda: collect_infojobs_public(targets)),
        ("LinkedIn", lambda: collect_linkedin_public(targets)),
        ("Indeed", collect_indeed_public),
    )
    for name, collect in collectors:
        try:
            batch, errs = collect()
        except Exception as exc:  # one broken site must not hide the others
            batch, errs = [], [f"{name}: {exc}"]
        all_items.extend(batch)
        all_errors.extend(errs)
    return all_items, all_errors
