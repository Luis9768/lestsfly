"""Collectors for Brazilian IT Public Exams (PCI Concursos, Concursos no Brasil SP/BR, Querido Diário)."""

from __future__ import annotations

import re
from datetime import date, timedelta

from bs4 import BeautifulSoup, Tag

from app.collectors.base import RawOpportunity, clean_html_text, polite_get_text, polite_pause, safe_get_json

# /concursos/<text> on PCI matches organisation names, not areas. /vagas/<role> lists the notices
# that really include that role, even when the listing itself only says "Vários Cargos".
PCI_ROLE_PAGES = (
    ("https://www.pciconcursos.com.br/vagas/tecnico-de-informatica", "Técnico de Informática"),
    ("https://www.pciconcursos.com.br/vagas/tecnico-de-tecnologia-da-informacao", "Técnico de Tecnologia da Informação"),
    ("https://www.pciconcursos.com.br/vagas/analista-de-sistemas", "Analista de Sistemas"),
    ("https://www.pciconcursos.com.br/vagas/analista-de-tecnologia-da-informacao", "Analista de Tecnologia da Informação"),
)
PCI_NACIONAL_URL = "https://www.pciconcursos.com.br/concursos/nacional/"
PCI_SUDESTE_URL = "https://www.pciconcursos.com.br/concursos/sudeste/"
CONCURSOS_BR_URLS = (
    ("https://concursosnobrasil.com/concursos/sp/", "Estado de São Paulo"),
    ("https://concursosnobrasil.com/concursos/br/", "Nacional"),
)
# The former host, api.queridodiario.ok.org.br, has no TLS certificate any more: the project moved here.
QUERIDO_DIARIO_URL = "https://api.queridodiario.org.br/gazettes"
QUERIDO_DIARIO_DAYS = 60
TARGET_IBGE_CODES = ["3513801", "3547809", "3548708", "3548807", "3529401", "3550308"]

TI_OR_BANK_REGEX = re.compile(
    r"\b(inform[aá]tica|tecnologia\s+da\s+informa[cç][aã]o|analista\s+de\s+sistemas|"
    r"desenvolvedor\w*|programador\w*|suporte\s+t[eé]cnico|processamento\s+de\s+dados|"
    r"banco\s+do\s+brasil|caixa\s+econ[oô]mica|bndes|banco\s+central|bacen|prodam|"
    r"prodesp|serpro|dataprev|ti|t\.i\.|anpd)\b",
    re.IGNORECASE,
)

_ABC_PLACES = (
    (re.compile(r"\bdiadema\b", re.I), "Diadema - SP"),
    (re.compile(r"\bs[aã]o\s+bernardo\s+do\s+campo\b", re.I), "São Bernardo do Campo - SP"),
    (re.compile(r"\bsanto\s+andr[eé]\b", re.I), "Santo André - SP"),
    (re.compile(r"\b(s[aã]o\s+caetano\s+do\s+sul|(?:fa)?uscs)\b", re.I), "São Caetano do Sul - SP"),
    (re.compile(r"\bmau[aá]\b", re.I), "Mauá - SP"),
    (re.compile(r"\b(ufabc|(?:do|grande)\s+abc)\b", re.I), "Grande ABC - SP"),
)
_MUNICIPAL_ORG = re.compile(
    r"\b(?:Prefeitura|C[âa]mara)(?:\s+Municipal)?"
    r"(?:\s+d[aeo]\s+(?:Munic[íi]pio|Est[âa]ncia(?:\s+(?:Tur[íi]stica|Balne[áa]ria|Hidromineral))?))?"
    r"\s+d[aeo]s?\s+(.+)$",
    re.IGNORECASE,
)
_GENERIC_ROLES = re.compile(r"\bv[aá]rios\s+cargos\b", re.IGNORECASE)
_TEACHING_ROLE = re.compile(r"^\s*(professor|docente|instrutor)\b[^,]*$", re.IGNORECASE)


def _abc_place(text: str) -> str | None:
    return next((place for pattern, place in _ABC_PLACES if pattern.search(text)), None)


def _notice_location(org: str, state: str) -> str:
    """City when the organisation is a municipality; otherwise only what the listing really says."""
    if not state:
        return "Nacional"
    if state == "SP" and (place := _abc_place(org)):
        return place
    if city := _MUNICIPAL_ORG.search(org):
        return f"{city.group(1).strip()} - {state}"
    return "Estado de São Paulo" if state == "SP" else state


def _extract_salary_from_text(text: str) -> str:
    m = re.search(r"(?:até\s+)?R\$\s*[\d\.]+,\d{2}(?:\s*(?:a|até)\s*R\$\s*[\d\.]+,\d{2})?", text)
    return m.group(0) if m else "Consultar Edital"


def _deadline(text: str) -> date | None:
    """Last date in texts such as "11/01 a 18/02/2027"."""
    dates = re.findall(r"(\d{2})/(\d{2})/(\d{4})", text)
    if not dates:
        return None
    day, month, year = map(int, dates[-1])
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _text(node: Tag | None) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)) if node else ""


def _parse_pci_listing(html_text: str, today: date | None = None) -> list[dict[str, str]]:
    """Open notices from any PCI listing page. Closed ones are dropped."""
    notices: list[dict[str, str]] = []
    # These pages reach 600 KB; parsing card by card is much faster than building the whole tree.
    for chunk in re.split(r'(?=<div class="(?:da|na)")', html_text)[1:]:
        card = BeautifulSoup(chunk, "html.parser")
        link = card.select_one(".ca a[href]")
        if not link:
            continue
        dates = _text(card.select_one(".ce"))
        closes = _deadline(dates)
        if closes and closes < (today or date.today()):
            continue
        details = card.select_one(".cd")
        role_node = details.select_one("span") if details else None
        roles = _text(role_node)
        if role_node and (education := _text(role_node.select_one("span"))):
            roles = roles.removesuffix(education).strip()  # the education level is nested in the role span
        notices.append(
            {
                "url": str(link["href"]),
                "org": _text(link),
                "headline": str(link.get("title") or "").strip() or _text(link),
                "state": _text(card.select_one(".cc")),
                "details": _text(details),
                "roles": roles,
                "dates": dates,
                "closes": closes.isoformat() if closes else "",
            }
        )
    return notices


def _pci_opportunity(notice: dict[str, str], it_roles: list[str]) -> RawOpportunity:
    if it_roles:
        lead = f"Concurso com vaga de TI: {', '.join(it_roles)}."
    elif TI_OR_BANK_REGEX.search(f"{notice['org']} {notice['roles']}"):
        lead = f"Cargos: {notice['roles']}."
    else:
        lead = "Concurso na sua região; a lista não informa se há cargo de informática, confira o edital."
    return RawOpportunity(
        source="pci_concursos",
        external_id=notice["url"].rstrip("/").split("/")[-1],
        kind="concurso",
        title=notice["headline"],
        company_or_org=notice["org"],
        location=_notice_location(notice["org"], notice["state"]),
        modality="Presencial",
        salary_text=_extract_salary_from_text(notice["details"]),
        description=f"{lead} {notice['org']}. {notice['details']}. Inscrições: {notice['dates'] or 'ver edital'}.",
        raw_url=notice["url"],
        extra={
            "edital_source": "PCI Concursos",
            "it_roles": it_roles,
            "it_role_confirmed": bool(it_roles),
            "registration_closes": notice["closes"],
        },
    )


def collect_pci_concursos() -> tuple[list[RawOpportunity], list[str]]:
    """Open notices with IT roles (SP and national), IT/bank organisations, and ABC municipal notices."""
    errors: list[str] = []
    notices: dict[str, dict[str, str]] = {}
    roles_by_url: dict[str, list[str]] = {}

    pages = [*PCI_ROLE_PAGES, (PCI_NACIONAL_URL, ""), (PCI_SUDESTE_URL, "")]
    for idx, (url, role) in enumerate(pages):
        if idx:
            polite_pause()
        text, err, refused = polite_get_text(url, timeout=20)
        if err or not text:
            errors.append(f"PCI Concursos ({role or url}): {err or 'página vazia'}")
            if refused:
                break
            continue
        listing = _parse_pci_listing(text)
        if not listing and 'class="ca"' not in text:
            errors.append(f"PCI Concursos ({role or url}): nenhum edital reconhecido, o layout pode ter mudado")
        for notice in listing:
            if notice["state"] not in ("SP", "") or _TEACHING_ROLE.match(notice["roles"]):
                continue
            it_match = TI_OR_BANK_REGEX.search(f"{notice['org']} {notice['roles']}")
            in_abc = notice["state"] == "SP" and _abc_place(notice["org"]) and _GENERIC_ROLES.search(notice["roles"])
            if not (role or it_match or in_abc):
                continue
            notices.setdefault(notice["url"], notice)
            if role:
                roles_by_url.setdefault(notice["url"], []).append(role)
    return [_pci_opportunity(n, roles_by_url.get(url, [])) for url, n in notices.items()], errors


def _parse_concursos_no_brasil(html_text: str, page_location: str) -> list[RawOpportunity]:
    """IT/bank organisations and ABC notices. The listing gives no roles, only names and vacancies."""
    items: list[RawOpportunity] = []
    for row in BeautifulSoup(html_text, "html.parser").select("tr"):
        link = row.select_one('td a[href*="concursosnobrasil.com/concurso"]')
        if not link:
            continue
        cells = row.select("td")
        url = str(link["href"])
        headline = str(link.get("title") or "").strip()
        org = _text(link)
        # "previsto" is a badge beside the organisation name: the notice is not published yet.
        planned = bool(re.search(r"\bprevisto$", _text(cells[0]), re.IGNORECASE))
        org = re.sub(r"\s*previsto$", "", org, flags=re.IGNORECASE)
        combined = f"{org} {headline}"

        # The SP page also highlights national notices; only its own have /sp/ in the address.
        state = "SP" if "/sp/" in url or _abc_place(org) else ""
        in_abc = state == "SP" and _abc_place(combined)
        if not (TI_OR_BANK_REGEX.search(combined) or in_abc):
            continue

        vacancies = _text(cells[1]) if len(cells) > 1 else ""
        status = "Edital ainda previsto, inscrições não abertas" if planned else "Edital publicado"
        location = _abc_place(combined) if in_abc else _notice_location(org, state)
        items.append(
            RawOpportunity(
                source="concursos_no_brasil",
                external_id=url.rstrip("/").split("/")[-1],
                kind="concurso",
                title=headline or f"Concurso {org}",
                company_or_org=org,
                location=location or page_location,
                modality="Presencial",
                salary_text="Consultar Edital",
                description=f"{status}: {org}. Vagas: {vacancies or 'não informado'}. "
                "A lista não informa os cargos, confira o edital.",
                raw_url=url,
                extra={"planned": planned, "it_role_confirmed": False},
            )
        )
    return items


def collect_concursos_no_brasil() -> tuple[list[RawOpportunity], list[str]]:
    """Scrape Concursos no Brasil for ABC municipal notices and national banking/IT organisations."""
    items: dict[str, RawOpportunity] = {}
    errors: list[str] = []
    for idx, (url, location) in enumerate(CONCURSOS_BR_URLS):
        if idx:
            polite_pause()
        text, err, refused = polite_get_text(url, timeout=15)
        if err or not text:
            errors.append(f"ConcursosNoBrasil ({location}): {err or 'página vazia'}")
            if refused:
                break
            continue
        if "<tr" not in text:
            errors.append(f"ConcursosNoBrasil ({location}): tabela não encontrada, o layout pode ter mudado")
        for opp in _parse_concursos_no_brasil(text, location):
            items.setdefault(opp.raw_url, opp)
    return list(items.values()), errors


def collect_querido_diario_ti() -> tuple[list[RawOpportunity], list[str]]:
    """Query Querido Diário API for municipal official gazettes in Diadema, ABC, and SP."""
    items: list[RawOpportunity] = []
    data, err = safe_get_json(
        QUERIDO_DIARIO_URL,
        params={
            "territory_ids": TARGET_IBGE_CODES,
            "querystring": '"concurso público" + ("tecnologia da informação" | "analista de sistemas" | "técnico em informática")',
            "published_since": (date.today() - timedelta(days=QUERIDO_DIARIO_DAYS)).isoformat(),
            "sort_by": "descending_date",
            "size": 10,
            "excerpt_size": 300,
            "number_of_excerpts": 2,
        },
        timeout=20,
    )
    if err or not isinstance(data, dict):
        reason = err or "resposta inesperada"
        if "timed out" in reason.lower():
            reason = "a API não respondeu a tempo"
        elif "HTTP 5" in reason:
            reason = f"servidor da API fora do ar ({reason.split(' on ')[0]})"
        return items, [f"Querido Diário: {reason}. Editais do ABC continuam vindo do PCI e do Concursos no Brasil."]

    for gazette in data.get("gazettes", []):
        city = gazette.get("territory_name") or "Região ABC/SP"
        state = gazette.get("state_code") or "SP"
        date_str = gazette.get("date") or ""
        excerpts = " ... ".join(clean_html_text(e) for e in (gazette.get("excerpts") or [])[:2])
        url = gazette.get("url") or gazette.get("txt_url") or ""
        if not url:
            continue
        items.append(
            RawOpportunity(
                source="querido_diario",
                external_id=f"{gazette.get('territory_id')}_{date_str}",
                kind="concurso",
                title=f"Diário Oficial ({city}/{state}) — Concurso/TI ({date_str})",
                company_or_org=f"Diário Oficial de {city}",
                location=f"{city} - {state}",
                modality="Presencial",
                salary_text="Consultar Diário Oficial",
                description=excerpts or f"Publicação oficial em {city}/{state} em {date_str}.",
                raw_url=url,
                extra={"publication_date": date_str},
            )
        )
    return items, []


def collect_all_concursos() -> tuple[list[RawOpportunity], list[str]]:
    """Run all IT public exam (concursos) collectors safely."""
    all_items: list[RawOpportunity] = []
    all_errors: list[str] = []
    for fn in (collect_pci_concursos, collect_concursos_no_brasil, collect_querido_diario_ti):
        try:
            batch, errs = fn()
        except Exception as exc:  # one broken site must not hide the others
            batch, errs = [], [f"{fn.__name__}: {exc}"]
        all_items.extend(batch)
        all_errors.extend(errs)
    return all_items, all_errors
