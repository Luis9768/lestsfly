"""Likely interview questions for a job, tied to the user's real projects."""

from __future__ import annotations

from typing import Any

_BY_CATEGORY = {
    "QA / Testes": [
        "Qual a diferença entre teste unitário, de integração e E2E? Quando usar cada um?",
        "Como você escreve um bom relato de bug?",
        "Como decide o que automatizar e o que testar manualmente?",
    ],
    "Cloud / Infra": [
        "Como você investiga um servidor Linux que parou de responder?",
        "Qual a diferença entre container e máquina virtual?",
        "Como aplica o princípio do menor privilégio em acessos (IAM)?",
    ],
    "Suporte / Help Desk": [
        "Um usuário diz que está sem internet. Quais são seus primeiros passos?",
        "Como você prioriza vários chamados abertos ao mesmo tempo?",
        "Conte como explicou algo técnico para alguém que não é da área.",
    ],
    "Dados / BI": [
        "Qual a diferença entre INNER JOIN e LEFT JOIN?",
        "Como investigaria uma consulta SQL lenta?",
        "Como confere se os números de um relatório estão corretos?",
    ],
    "Segurança": [
        "Qual a diferença entre autenticação e autorização?",
        "O que você faria ao perceber um possível vazamento de dados?",
    ],
    "Desenvolvimento": [
        "Explique os pilares da orientação a objetos com um exemplo seu.",
        "Como você projeta uma API REST: rotas, códigos de status e validação?",
        "Como você organiza o trabalho no Git quando há mais gente no projeto?",
    ],
}
_BEHAVIOURAL = [
    "Fale um pouco sobre você.",
    "Conte um problema difícil que resolveu e como chegou à solução.",
    "Conte uma vez em que errou e o que mudou depois.",
    "Por que esta vaga e esta empresa?",
]
_TO_ASK = [
    "Como é o dia a dia de quem ocupa esta vaga?",
    "Como a equipe acompanha e apoia quem está começando?",
    "Quais são os próximos passos do processo?",
]


def build_interview_prep(resume: dict[str, Any], opp: dict[str, Any]) -> str:
    lines = [f"# Preparação para entrevista: {opp['title']}", f"{opp['company_or_org']} · {opp['location']}", ""]

    def section(title: str, items: list[str]) -> None:
        if items:
            lines.extend([f"## {title}", *(f"- {item}" for item in items), ""])

    section("Perguntas técnicas prováveis", _BY_CATEGORY.get(opp["category"], _BY_CATEGORY["Desenvolvimento"]))
    section(
        "Sobre o que a vaga pede e você conhece",
        [f"Onde você usou {skill} e qual foi o seu papel?" for skill in opp.get("matching_skills", [])[:8]],
    )
    section(
        "O que a vaga cita e não está no seu currículo",
        [
            f"{skill}: estude o básico e, se perguntarem, diga com honestidade em que ponto você está."
            for skill in opp.get("missing_skills", [])[:8]
        ],
    )
    for project in resume.get("projects", []):
        section(
            f"Seu projeto: {project['name']}",
            [
                "Qual problema ele resolve e o que você fez pessoalmente?",
                "Qual foi a decisão técnica mais difícil? O que faria diferente hoje?",
                *(f"Tenha na ponta da língua: {fact}" for fact in project.get("ats_bullets", [])[:1]),
            ],
        )
    section("Comportamentais", _BEHAVIOURAL)
    section("Perguntas para você fazer", _TO_ASK)
    return "\n".join(lines)
