"""Common collector types, HTML cleanup, HTTP helper, and deduplication."""

from __future__ import annotations

import hashlib
import html
import json
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import requests

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}

TARGETS_PATH = Path(__file__).resolve().parents[2] / "data" / "targets.json"
DEFAULT_SEARCH_TERMS = ["desenvolvedor junior", "estagio ti", "suporte ti", "qa junior"]
MAX_RETRY_WAIT_SECONDS = 30.0


@dataclass
class RawOpportunity:
    source: str
    external_id: str
    kind: str  # "vaga" | "concurso"
    title: str
    company_or_org: str
    location: str
    modality: str
    salary_text: str
    description: str
    raw_url: str
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def dedup_hash(self) -> str:
        normalized = "|".join(
            [
                self.kind.strip().lower(),
                self.source.strip().lower(),
                self.external_id.strip().lower() or self.raw_url.strip().lower(),
                re.sub(r"\s+", " ", self.title.strip().lower()),
                re.sub(r"\s+", " ", self.company_or_org.strip().lower()),
            ]
        )
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]


def clean_html_text(raw: str) -> str:
    """Strip HTML tags and collapse whitespace cleanly."""
    if not raw:
        return ""
    # Greenhouse sends its HTML escaped, so tags only appear after unescaping.
    raw = html.unescape(raw) if "&lt;" in raw else raw
    text = re.sub(r"<(br|p|div|li|tr)[^>]*>", "\n", raw, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def safe_get_json(
    url: str,
    params: dict[str, Any] | None = None,
    timeout: int = 12,
    headers: dict[str, str] | None = None,
) -> tuple[Any | None, str | None]:
    """Perform a GET request returning parsed JSON or an error string."""
    try:
        resp = requests.get(
            url,
            params=params,
            headers={**DEFAULT_HEADERS, **(headers or {})},
            timeout=timeout,
        )
        if resp.status_code >= 400:
            return None, f"HTTP {resp.status_code} on {url}"
        return resp.json(), None
    except Exception as exc:
        return None, f"{url}: {exc}"


def safe_get_text(
    url: str,
    params: dict[str, Any] | None = None,
    timeout: int = 12,
    headers: dict[str, str] | None = None,
) -> tuple[str | None, str | None]:
    """Perform a GET request returning text or an error string."""
    try:
        resp = requests.get(
            url,
            params=params,
            headers={**DEFAULT_HEADERS, **(headers or {})},
            timeout=timeout,
        )
        if resp.status_code >= 400:
            return None, f"HTTP {resp.status_code} on {url}"
        resp.encoding = resp.apparent_encoding or "utf-8"
        return resp.text, None
    except Exception as exc:
        return None, f"{url}: {exc}"


def load_search_terms(targets: dict[str, Any] | None = None) -> list[str]:
    """Search terms from the given targets, or from data/targets.json when none are given."""
    if targets is None:
        try:
            targets = json.loads(TARGETS_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            targets = {}
    return list(targets.get("search_terms") or DEFAULT_SEARCH_TERMS)


def parse_retry_after(value: str | None) -> float | None:
    """Seconds asked for by a Retry-After header, given as a number or as an HTTP date."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def polite_get_text(
    url: str, params: dict[str, Any] | None = None, timeout: int = 12
) -> tuple[str | None, str | None, bool]:
    """GET that respects rate limits. Returns (text, error, refused).

    A 429 is retried once, after Retry-After or a jittered pause. If the site asks for a longer
    wait than MAX_RETRY_WAIT_SECONDS, we give up instead of returning early. `refused` means the
    site does not want more requests now, so the caller must stop calling it in this run.
    """
    for attempt in range(2):
        try:
            resp = requests.get(url, params=params, headers=DEFAULT_HEADERS, timeout=timeout)
        except requests.RequestException as exc:
            return None, f"{url}: {exc}", False
        if resp.status_code == 429:
            asked = parse_retry_after(resp.headers.get("Retry-After"))
            wait = (asked if asked is not None else 5.0) + random.uniform(0.5, 3.0)
            if attempt == 0 and (asked or 0) <= MAX_RETRY_WAIT_SECONDS:
                time.sleep(wait)
                continue
            detail = f", o site pediu {asked:.0f}s de espera" if asked else ""
            return None, f"HTTP 429 (limite de requisições{detail})", True
        if resp.status_code in (401, 403, 999):
            return None, f"HTTP {resp.status_code} (acesso automático recusado)", True
        if resp.status_code >= 400:
            return None, f"HTTP {resp.status_code} on {url}", False
        resp.encoding = resp.apparent_encoding or "utf-8"
        return resp.text, None, False
    return None, "HTTP 429 (limite de requisições)", True


def polite_pause() -> None:
    """Short jittered pause between two requests to the same site."""
    time.sleep(random.uniform(1.0, 2.0))
