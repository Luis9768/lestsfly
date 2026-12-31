"""Decide which jobs belong in the radar: IT roles, at the user's level, open to the user.

The title decides, because company boilerplate mentions "tecnologia" in every sales job.
Levels, extra blocked words and accepted technologies come from data/targets.json ("job_filter").
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_IT_ROLE = re.compile(
    r"\b(ti|t i|tecnologia da informacao|(estagi\w+|trainee|jovem aprendiz|analista|tecnic\w+) (de |em )?tecnologia|"
    r"informatica|desenvolvedor\w*|desenvolvimento (de )?(sistemas?|softwares?|web|mobile|aplicac\w+)|"
    r"developer|dev|programador\w*|programacao|software|full ?stack|back ?end|front ?end|web ?designer|"
    r"devops|devsecops|sre|qa|quality assurance|qualidade de software|tester|"
    r"testes? (de )?(software|sistemas?|automatizad\w+)|automacao de testes|"
    r"suporte (tecnico|n[123]|a sistemas|a usuarios|ao usuario|de sistemas)|technical support|it (support|intern|analyst)|"
    r"(analista|tecnic\w+|assistente|auxiliar|estagi\w+) (de |em )?suporte(?! (comercial|administrativo|ao cliente|operacional|a vendas))|"
    r"(analista|tecnic\w+|estagi\w+) (de |em )?testes?|implantacao de (sistemas?|softwares?)|"
    r"estagi\w+ (\d{4} )?(de |em )?(tecnologia|desenvolvimento$)|(analista|estagi\w+) (de )?(soc|noc)|data analytics|"
    r"seguranca cibernetica|help ?desk|service ?desk|field service|"
    r"(analista|analise|administrador\w*|tecnic\w+|assistente|auxiliar|estagi\w+) (de |em )?(sistemas|redes|infraestrutura)|"
    r"infra|cloud|computacao em nuvem|"
    r"(banco|bancos|analista|analise|engenheir\w+|engenharia|ciencia|cientista|arquitet\w+|estagi\w+) (de |em )?dados|"
    r"data (analyst|engineer|scientist|science)|dba|sql|power bi|business intelligence|bi|"
    r"seguranca da informacao|ciberseguranca|cyber ?security|machine learning|inteligencia artificial)\b"
)

# Roles that mention IT words but are not IT work.
_NOT_IT_ROLE = re.compile(
    r"\b(vendedor\w*|vendas|sales|comercial|executiv\w+ de (contas|negocios)|account executive|"
    r"professor\w*|instrutor\w*|recrutador\w*|recruiter|tech recruiter|advogad\w+|motorista|"
    r"redes sociais|social media|telemarketing|logistic\w+)\b"
)

_LEVELS = {
    "pleno": r"\b(pleno|plena|pl|mid ?level)\b",
    "senior": r"\b(senior|sr)\b",
    "especialista": r"\b(especialista|specialist|expert)\b",
    "lideranca": (
        r"\b(staff|principal|tech lead|lead|lider|coordenador\w*|gerente|manager|head|"
        r"supervisor\w*|diretor\w*|arquitet\w+)\b"
    ),
}
_ENTRY_LEVEL = re.compile(r"\b(junior|jr|trainee|estagi\w+|intern|internship|aprendiz|assistente|auxiliar)\b")

_PCD = re.compile(r"\b(pcds?|pessoas? com deficiencia)\b")
_PCD_WELCOME = re.compile(r"\b(tambem|inclusive|aberta a todos|extensiva)\b")
# Descriptions often say "vagas também destinadas a PcD"; only explicit exclusivity counts there.
_PCD_EXCLUSIVE = re.compile(
    r"(?<!nao )\b(exclusiv\w+|somente|apenas) (para |a |as |ao |aos )?(candidat\w+ )?"
    r"(pcds?|pessoas? com deficiencia)\b"
)

_TECHNOLOGIES = (
    "java", "kotlin", "python", "php", "ruby", "rails", "golang", "go", "rust", "scala", "swift", "ios",
    "android", "flutter", "delphi", "cobol", "abap", "sap", "salesforce", "servicenow", "totvs", "protheus",
    "advpl", "oracle", "pl sql", "c", "c++", "c#", ".net", "asp.net", "vb", "angular", "vue", "react",
    "react native", "next.js", "node", "node.js", "typescript", "javascript", "laravel", "wordpress",
    "power bi", "mainframe", "genexus", "clipper", "progress", "magento", "vtex", "elixir", "perl", "unity",
    "spring", "sql server", "postgresql", "mysql", "aws", "azure", "gcp", "linux", "docker", "playwright",
    "selenium", "cypress",
)


def normalize_title(text: str) -> str:
    """Lowercase, no accents, separators as single spaces. Keeps the symbols of C#, C++ and .NET."""
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    plain = re.sub(r"\([ao]s?\)", "", plain)
    plain = re.sub(r"[^a-z0-9+#.]+", " ", plain)
    return re.sub(r"\s+", " ", re.sub(r"\.(?![a-z])", " ", plain)).strip()


def _mentions(text: str, tech: str) -> bool:
    return bool(re.search(rf"(?<![\w.+#]){re.escape(tech)}(?![\w+#])", text))


def technologies_in(text: str) -> list[str]:
    normalized = normalize_title(text)
    return [tech for tech in _TECHNOLOGIES if _mentions(normalized, tech)]


def is_entry_level(title: str) -> bool:
    return bool(_ENTRY_LEVEL.search(normalize_title(title).replace(".", " ")))


def rejection_reason(title: str, description: str, targets: dict[str, Any]) -> str | None:
    """Return why the job does not fit, or None when it should be scored."""
    rules = targets.get("job_filter", {})
    # Company names such as C&A are not the C language.
    title = re.sub(r"\b\w&\w\b", " ", title)
    with_symbols = normalize_title(title)
    words = re.sub(r"[.+#]", " ", with_symbols)
    words = re.sub(r"\s+", " ", words).strip()

    if rules.get("exclude_pcd_exclusive", True):
        in_title = _PCD.search(words) and not _PCD_WELCOME.search(words)
        body = re.sub(r"[.+#\s]+", " ", normalize_title(description))
        in_body = any(
            not re.search(r"\b(tambem|alem d\w+)\b", body[max(0, m.start() - 80):m.start()])
            for m in _PCD_EXCLUSIVE.finditer(body)
        )
        if in_title or in_body:
            return "Exclusiva para PcD"

    technologies = [t for t in _TECHNOLOGIES if _mentions(with_symbols, t)]
    # "Analista de Dados - Vendas" is IT: what follows the role is only the department.
    role = normalize_title(re.split(r"\s[-–—|]\s", title.strip())[0])
    role_is_it = bool(_IT_ROLE.search(role)) and not _NOT_IT_ROLE.search(role)
    if not role_is_it and (_NOT_IT_ROLE.search(words) or not (_IT_ROLE.search(words) or technologies)):
        return "Não é vaga de TI"

    if not (_ENTRY_LEVEL.search(words)):
        for level in rules.get("blocked_levels", ["senior", "especialista", "lideranca"]):
            if level in _LEVELS and re.search(_LEVELS[level], words):
                return f"Nível acima do seu ({level})"

    known = {normalize_title(t) for t in rules.get("known_technologies", [])}
    if known and technologies and not known.intersection(technologies):
        return f"Tecnologia fora do seu currículo ({', '.join(technologies)})"

    for term in rules.get("blocked_title_words", []):
        if term and _mentions(with_symbols, normalize_title(term)):
            return f"Palavra bloqueada ({term})"
    return None
