"""Scam check: typical Brazilian job scams are caught, ordinary postings are not. All texts are fictional."""

import unittest

from app.ai.job_safety import HIGH, OK, WARNING, assess_risk

URL = "https://empresaficticia.gupy.io/jobs/1"


def level(text: str, company: str = "Empresa Fictícia", url: str = URL) -> str:
    return assess_risk("Desenvolvedor Júnior", company, text, url)["level"]


class ScamTests(unittest.TestCase):
    def test_scams_are_high(self) -> None:
        for text in (
            "Taxa de inscrição: R$ 50,00.",
            "Para garantir sua vaga, pague a taxa de cadastro.",
            "É necessário o pagamento de R$ 80 para reservar a vaga.",
            "Faça um pix de R$ 35 para liberar o seu cadastro.",
            "Você deve pagar o exame admissional.",
            "O uniforme fica por conta do candidato.",
            "Contratação após curso obrigatório pago.",
            "Exige investimento inicial de R$ 200.",
            "Não exige experiência, pague a taxa de matrícula e comece amanhã.",
            "Sem experiência? Pague a taxa de matrícula e comece amanhã.",
            "Não cobramos nada no primeiro mês. Depois pague a taxa de inscrição.",
            "Envie foto do RG e CPF pelo WhatsApp 11 90000-0000.",
            "Chame no WhatsApp. Mande seus documentos para agilizar.",
            "Envie seus dados bancários para o depósito do salário.",
            "Informe sua senha do e-mail.",
            "Mande uma selfie segurando o documento.",
            "Ganhe até R$ 300 por dia curtindo fotos! Chame no Telegram.",
            "<p>Envie c&oacute;pia do <b>CPF</b> por WhatsApp</p>",
            "Renda extra em casa: https://chat.whatsapp.com/abc",
        ):
            with self.subTest(text):
                self.assertEqual(level(text), HIGH)

    def test_warnings(self) -> None:
        for text in (
            "Interessados, chamar no WhatsApp 11 90000-0000.",
            "Cadastre-se em https://bit.ly/ficticio",
            "Cadastre-se em bit.ly/ficticio",
            "Início imediato, sem entrevista.",
            "Trabalhe poucas horas por dia.",
        ):
            with self.subTest(text):
                self.assertEqual(level(text), WARNING)
        self.assertEqual(level("Vaga de suporte.", company="Confidencial"), WARNING)
        self.assertEqual(level("Vaga de suporte.", company=""), WARNING)

    def test_links(self) -> None:
        for url in (
            "https://bit.ly/x", "https://wa.me/5511900000000", "http://empresaficticia.gupy.io/jobs/1", "",
            "https://xn--gpy-hoa.io/jobs/1", "https://[quebrado",
        ):
            with self.subTest(url):
                self.assertEqual(level("Vaga de suporte.", url=url), HIGH)
        for url in ("https://infojobs.com.br.evil.com/vaga", "https://evil-gupy.io/jobs/1"):
            self.assertEqual(level("Vaga de suporte.", url=url), WARNING)


class OrdinaryPostingTests(unittest.TestCase):
    def test_ordinary_postings_are_ok(self) -> None:
        for text in (
            "Desenvolver funcionalidades de Pix, boletos e pagamento para clientes.",
            "Manter o fluxo de Pix para cadastro de lojistas e o pagamento de boletos.",
            "Tokenização dos dados do cartão e envio de código de verificação por SMS.",
            "Não cobramos taxa de inscrição.",
            "Nunca solicitamos pagamento de taxa de cadastro nem dados bancários.",
            "A empresa não realiza cobrança de taxa de matrícula em nenhuma etapa.",
            "Processo gratuito, sem taxa de inscrição.",
            "Você não precisa pagar o curso.",
            "Jamais envie seus documentos por WhatsApp.",
            "Desconfie de quem pede para pagar a inscrição.",
            "Seus dados pessoais serão tratados conforme a LGPD (Lei 13.709/2018), incluindo nome, CPF e e-mail.",
            "Será necessário informar o CPF na etapa de cadastro da plataforma.",
            "Após a aprovação, você deverá enviar documentos pelo portal de admissão.",
            "Atendimento aos clientes por e-mail, chat e WhatsApp.",
            "Criar chatbot em que clientes possam enviar documentos pelo WhatsApp.",
            "Benefícios: curso pago pela empresa e treinamento pago.",
            "Monitorar a taxa de matrícula e a taxa de contratação.",
            "Acompanhar as últimas horas de processamento e analisar o investimento inicial dos projetos.",
            "",
        ):
            with self.subTest(text):
                result = assess_risk("Desenvolvedor Júnior", "Empresa Fictícia", text, URL)
                self.assertEqual(result["level"], OK, result)

    def test_uncaptured_company_is_not_alarming(self) -> None:
        self.assertEqual(level("Vaga.", company="Empresa via InfoJobs", url="https://www.infojobs.com.br/vaga-1"), OK)

    def test_missing_values_do_not_crash(self) -> None:
        self.assertEqual(assess_risk("Dev", "Empresa", None, URL)["level"], OK)


if __name__ == "__main__":
    unittest.main()
