"""Heuristic scam check for job postings. It flags warning signs; it cannot prove a job is real.

"alto" blocks the automatic application, so those rules require wording aimed at the candidate:
IT postings legitimately mention Pix, cards, documents and WhatsApp as things the job works with.
"""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import urlparse

from app.ai.job_filter import normalize_title

HIGH, WARNING, OK = "alto", "atencao", "ok"

# Exact registrable domains where postings are expected to live.
TRUSTED_HOSTS = (
    "gupy.io", "greenhouse.io", "infojobs.com.br", "vagas.com.br", "linkedin.com", "indeed.com", "remotive.com",
)
_MESSENGER_HOSTS = ("wa.me", "chat.whatsapp.com", "api.whatsapp.com", "t.me")
_SHORTENERS = (
    "bit.ly", "tinyurl.com", "cutt.ly", "t.co", "is.gd", "encurtador.com.br", "forms.gle",
) + _MESSENGER_HOSTS

_MESSENGER = r"(whatsapp|whats app|whats|wpp|zap|zapzap|telegram)"
_FILL = r"(o |a |os |as |um |uma |sua |seu |suas |seus |de |do |da |dos |das |para |via |por |e )*"
_SECURE = r"(garantir|reservar|reserva|liberar|liberacao|confirmar|participar|inscricao|cadastro|matricula|contratacao|vaga)"
_ITEM = r"(material|kit|uniforme|epi|exames?( admissiona(l|is))?|curso|treinamento|certificado)"

_PAY_REASON = "Fala em pagamento para participar ou ser contratado"
_FEES: list[tuple[str, str]] = [
    (
        r"\btaxa (unica |simbolica |administrativa |obrigatoria |de |da |do |para |a |o |sua )*"
        r"(inscricao|cadastro|matricula|reserva|reservar|garantir|liberar|liberacao|exames?|treinamento|processo seletivo)\b",
        _PAY_REASON,
    ),
    (
        r"\b(pague|pagar|deposit\w+|transfira|faca|fazer|envie|enviar|efetue|efetuar|realize|realizar|mediante|necessario|cobramos)\b"
        rf"( \w+){{0,3}} (pagamento|pix|boleto|deposito|taxa|valor|r [0-9]+)\b( \w+){{0,4}} (para|da|do) {_FILL}({_SECURE}|{_ITEM})\b",
        _PAY_REASON,
    ),
    (rf"\b(pague|pagar) {_FILL}({_SECURE}|{_ITEM})\b", _PAY_REASON),
    (rf"\b{_ITEM}( \w+){{0,4}} por (sua )?conta d[oa] candidat", "Repassa custos ao candidato"),
    (r"\bcurso( \w+)? pago\b(?! pel)", "Exige curso pago"),
    (
        r"\b(exige|requer|necessario|faca|mediante|com)( \w+){0,2} investimento inicial\b|\binvestimento inicial de r?\b ?[0-9]",
        "Exige investimento inicial",
    ),
]
# "Não cobramos taxa de inscrição" and HR indicators such as "reduzir a taxa de matrícula".
_NO_FEE = re.compile(
    r"\b(nao|nunca|jamais|nenhum\w*)( \w+){0,3} (cobr\w+|solicit\w+|ped(e|ir|imos)|exig\w+|pag(a|ar|amos|amento)|depositar|ha|existe\w*|realiz\w+|enviar|informar|mandar|fazer|fazemos)"
    r"(?!( \w+)? experiencia)|\b(nao|nunca|jamais) (envie|informe|mande|pague|faca)|\b(nao ha|sem|isent\w+|desconfie|cuidado|golpes?|fraudes?|"
    r"aument\w+|melhor\w+|acompanh\w+|monitor\w+|analis\w+|reduz\w+|otimiz\w+|indicador\w*|metricas?)\b(?! experiencia)"
)

_SEND = r"(envie|mande|encaminhe|informe|passe|forneca|enviar|mandar|encaminhar|informar|enviando|mandando)"
_SECRETS = (
    r"(dados bancarios|dados da conta|chave pix|selfie|senhas?|(numero|dados|foto) do cartao|cartao|cvv|"
    r"codigo (de verificacao|sms|recebido)|codigo que)"
)
_DOCUMENTS = r"(cpf|rg|cnh|documentos?|comprovante de residencia|carteira de trabalho|selfie|dados pessoais)"
_ASKS_SECRET = re.compile(
    rf"\b(envie|mande|encaminhe|informe|passe|forneca) {_FILL}(\w+ e (o |a |sua |seu )?)?{_SECRETS}\b|"
    rf"\b{_SEND} (o |a |os |as )?(sua|seu|suas|seus) {_SECRETS}\b"
)
_ASKS_DOCUMENT = re.compile(
    rf"\b{_SEND}\b( \w+){{0,6}} {_DOCUMENTS}\b|\b(foto|copia|frente e verso) d[oae]s? (seu |seus )?{_DOCUMENTS}\b"
)
# The people the product serves, not the candidate.
_ABOUT_USERS = re.compile(r"\b(clientes?|usuari\w+|pacientes?|fornecedor\w*|lojistas?|consumidor\w*)\b")
_CONTACT = re.compile(
    r"\b(chame|chamar|chama|entre em contato|entrar em contato|interessad\w+|curriculos?|candidat\w+|"
    r"envie|mande|fale|falar com|inscricoes|inscreva|grupo|link|clique|somente|apenas|pelo numero)\b"
)
_EASY_MONEY = re.compile(
    r"\b(renda extra|ganh(e|os|ar) (ilimitad\w+|(de |ate |mais de |entre )*(r )?[0-9]+)|dinheiro (rapido|facil)|"
    r"seja seu proprio chefe|curtir (videos?|fotos?|publicac\w+)|assistir videos?|avaliar produtos (online|em casa|e ganh\w+)|"
    r"poucas horas por dia|r [0-9 ]+ (por|ao) dia)\b"
)
_NO_INTERVIEW = re.compile(r"\b(?<!nao )(sem entrevista|contratacao garantida|vaga garantida)\b")


def host_in(url: str, hosts: tuple[str, ...]) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return any(host == h or host.endswith("." + h) for h in hosts)


def _sentences(text: str) -> list[str]:
    """Normalized sentences, so that one sentence's negation does not excuse the next one."""
    parts = re.split(r"(?:[.!?;]+(?=\s|$))|[\n\r•]+", text)
    cleaned = (re.sub(r"[.+#\s]+", " ", normalize_title(p)).strip() for p in parts)
    return [c for c in cleaned if c]


def _text_risks(sentences: list[str], messenger_link: bool) -> tuple[list[str], list[str]]:
    high: list[str] = []
    warnings: list[str] = []
    easy_money = any(_EASY_MONEY.search(s) for s in sentences)
    contact = messenger_link
    for i, sentence in enumerate(sentences):
        for pattern, reason in _FEES:
            for match in re.finditer(pattern, sentence):
                # The negation may be right before the match or inside it ("não é preciso pagar...").
                before = sentence[max(0, match.start() - 70):match.start() + 12]
                if not _NO_FEE.search(before):
                    high.append(reason)
        about_users = _ABOUT_USERS.search(sentence)
        asked = None if about_users else _ASKS_SECRET.search(sentence)
        if asked and not _NO_FEE.search(sentence[:asked.end()]):
            high.append("Pede dados bancários, senha, selfie ou código no anúncio")
        nearby = " ".join(sentences[max(0, i - 1):i + 2])
        by_messenger = re.search(rf"\b{_MESSENGER}\b", nearby) or messenger_link
        asked = None if about_users else _ASKS_DOCUMENT.search(sentence)
        if asked and by_messenger and not _NO_FEE.search(sentence[:asked.end()]):
            high.append("Pede documentos por WhatsApp/Telegram")
        if re.search(rf"\b{_MESSENGER}\b", sentence) and not about_users and (
            _CONTACT.search(sentence) or re.search(rf"\b{_MESSENGER}( \w+){{0,2}} [0-9]{{2}} ?[0-9]{{4}}", sentence)
        ) and not _NO_FEE.search(sentence):
            contact = True
    if contact:
        warnings.append("Contato por WhatsApp/Telegram: confirme com a empresa por canal oficial")
    if easy_money:
        (high if contact else warnings).append("Promessa de ganho fácil")
    if any(_NO_INTERVIEW.search(s) for s in sentences):
        warnings.append("Pressa ou contratação sem entrevista")
    return high, warnings


_LINK = re.compile(
    r"(?:https?://|\b(?=(?:bit\.ly|wa\.me|t\.me|chat\.whatsapp\.com|tinyurl\.com|cutt\.ly|forms\.gle)/))[^\s\"'<>)]+"
)


def assess_risk(title: str, company: str, description: str, url: str) -> dict[str, Any]:
    """Return {"level": "ok"|"atencao"|"alto", "reasons": [...]} for a posting."""
    raw = html.unescape(html.unescape(description or ""))
    visible = re.sub(r"<[^>]+>", " ", re.sub(r"</(p|li|h\d|div|ul|ol)>|<br\s*/?>", "\n", raw, flags=re.I))
    links = [link if "://" in link else f"https://{link}" for link in _LINK.findall(raw)]
    messenger_link = any(host_in(link, _MESSENGER_HOSTS) for link in links)
    high, warnings = _text_risks(_sentences(f"{title or ''}\n{visible}"), messenger_link)

    try:
        parsed = urlparse(url or "")
        host = (parsed.hostname or "").lower()
    except ValueError:
        parsed, host = urlparse(""), ""
    if parsed.scheme != "https" or not host:
        high.append("Link sem conexão segura (https)")
    elif host.startswith("xn--") or ".xn--" in host or not host.isascii():
        high.append("Endereço com caracteres disfarçados")
    elif host_in(url, _SHORTENERS):
        high.append("Link encurtado ou direto para mensageiro/formulário")
    elif not host_in(url, TRUSTED_HOSTS):
        warnings.append(f"Site fora das plataformas conhecidas ({host})")

    if any(host_in(link, _SHORTENERS) and not host_in(link, _MESSENGER_HOSTS) for link in links):
        warnings.append("Anúncio traz link encurtado ou formulário")
    # "Empresa via InfoJobs" only means the collector did not capture the name.
    if not (company or "").strip() or re.search(r"\bconfidencial\b", company.lower()):
        warnings.append("Empresa não identificada no anúncio")

    level = HIGH if high else WARNING if warnings else OK
    return {"level": level, "reasons": list(dict.fromkeys(high + warnings))}
