"""Short cover letter assembled only from facts already present in the tailored resume."""

from __future__ import annotations

import json
import re
from typing import Any


def _known_company(name: str) -> str:
    return "" if re.search(r"empresa via|confidencial", name, re.I) else name.strip()


def build_cover_letter(resume: dict[str, Any], opp: dict[str, Any]) -> str:
    personal = resume["personal"]
    name = " ".join(word.capitalize() for word in personal["full_name"].split())
    company = _known_company(opp["company_or_org"])
    greeting = f"Olá, equipe {company}!" if company else "Olá!"
    where = f" na {company}" if company else ""

    studies = "; ".join(f"{e['degree']}, {e['institution']} ({e['status']})" for e in resume.get("education", []))
    paragraphs = [greeting, f"Quero me candidatar à vaga de {opp['title'].strip()}{where}."]
    if studies:
        paragraphs.append(f"Minha formação: {studies}.")

    facts = json.dumps([resume.get("skills", []), resume.get("projects", [])], ensure_ascii=False).lower()
    skills = [
        skill
        for skill in opp.get("matching_skills", [])
        if re.search(rf"(?<!\w){re.escape(skill.lower())}(?!\w)", facts)
    ][:6]
    if skills:
        paragraphs.append(f"Da descrição da vaga, já trabalhei ou estudei com {_join(skills)}.")

    project = next(iter(resume.get("projects", [])), None)
    if project and project.get("ats_bullets"):
        short_name = project["name"].split(" — ")[0]
        paragraphs.append(f"Um projeto que mostra isso é o {short_name}: {_lower_first(project['ats_bullets'][0])}")

    paragraphs.append("Fico à disposição para conversar. Obrigado pela atenção!")
    contact = " | ".join(v for v in (personal.get("phone"), personal.get("email"), personal.get("linkedin")) if v)
    return "\n\n".join(paragraphs) + f"\n\n{name}\n{contact}\n"


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " e " + items[-1]


def _lower_first(text: str) -> str:
    """Keep acronyms such as "API em C#" untouched."""
    return text if text[:2].isupper() else text[:1].lower() + text[1:]
