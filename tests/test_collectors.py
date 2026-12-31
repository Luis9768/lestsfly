"""Collectors parse listing pages and respect rate limits. Every posting below is fictional; no network is used."""

import unittest
from datetime import date
from unittest.mock import Mock, patch

from app.collectors import base, concursos_ti, jobs_portals

PCI_CARD = """
<div class="na" data-url="https://www.pciconcursos.com.br/noticias/{slug}">
<div class="ca"><a href="https://www.pciconcursos.com.br/noticias/{slug}" title="{headline}">{org}</a>
<div class="cb"><img src="x.png" title="{headline}"></div>
<div class="cc">{state}</div>
<div class="cd">12 vagas até R$ 4.321,00<br><span>{roles}<br><span>Médio / Superior</span></span>
</div><div class="ce"><span>{dates}</span></div>
<div class="clear"></div></div></div>
"""


def pci_card(slug, org, state="SP", roles="Vários Cargos", dates="10/01 a 20/02/2099"):
    return PCI_CARD.format(slug=slug, org=org, state=state, roles=roles, dates=dates, headline=f"{org} abre concurso")


CNB_PAGE = """
<table><thead><tr><th>Órgão</th><th>Vagas</th></tr></thead><tbody>
<tr class="destaque"><td> <a href="https://concursosnobrasil.com/concurso-banco-exemplo/"
 title="Banco Central: edital fictício"> Banco Central </a></td><td class="center"> 7</td></tr>
<tr><td> <a href="https://concursosnobrasil.com/concursos/sp/2099/01/01/exemplo-diadema/"
 title="Concurso fictício de Diadema"> Prefeitura de Diadema</a><span>previsto</span></td><td class="center"> Várias</td></tr>
<tr><td> <a href="https://concursosnobrasil.com/concursos/sp/2099/01/02/exemplo-distante/"
 title="Concurso fictício distante"> Prefeitura de Vila Inventada </a></td><td class="center"> 3</td></tr>
</tbody></table>
"""

VAGAS_PAGE = """
<ul><li class="vaga odd "><header class="clearfix"><div class="informacoes-header"><h2 class="cargo">
<a class="link-detalhes-vaga" data-id-vaga="1001" title="Estágio em TI &amp; Dados" id="v1001" href="/vagas/v1001/exemplo">
 Estágio em TI</a></h2>
<span class="emprVaga"> Empresa Fictícia Um </span>
<div class="nivelQtdVagas"><span class="nivelVaga"> Estágio </span></div></div></header>
<div class="detalhes"><p>Apoiar o time de <mark>TI</mark> em regime híbrido</p></div>
<footer><div class="vaga-local"><i class="bx bx-map"></i> Santo André / SP
<div class="tooltip-place"><div class="tooltip-text">Aceita candidaturas de cidades próximas</div></div></div></footer>
</li></ul>
"""

INFOJOBS_CARD = """
<div class="card js_rowCard"><div class="pt-24 js_vacancyLoad js_cardLink" data-href="/vaga-de-exemplo__{id}.aspx" data-id="{id}">
<div class="d-flex"><a href="/vaga-de-exemplo__{id}.aspx"><h2 class="h3 js_vacancyTitle"> QA Júnior </h2></a></div>
<div class="d-flex align-items-baseline">
<div class="mr-8"><div class="text-nowrap"><span class="font-weight-bold text-body">4,5</span>
<svg class="icon icon-star icon-size-16"></svg></div></div>
<div class="text-body">{company}</div></div>
<div class="mb-8"> {city}<span class="js_divUserVagaDistance" hidden>, <span>0</span> Km de você.</span></div>
<div class="d-inline-flex flex-wrap mb-8 text-medium">
<div><svg class="icon icon-money icon-size-16"></svg> R$ 2.000,00 </div>
<div><svg class="icon icon-suitcase icon-size-16"></svg> Sem experiência </div>
<div><svg class="icon icon-disability icon-size-16"></svg><span>PcD</span></div>
<div><svg class="icon {icon} icon-size-16"></svg> {workplace} </div></div>
<div class="text-medium"> Testar um sistema imaginário. </div></div></div>
"""

LINKEDIN_PAGE = """
<li><div class="base-card base-search-card job-search-card" data-entity-urn="urn:li:jobPosting:{id}">
<a class="base-card__full-link" href="https://br.linkedin.com/jobs/view/exemplo-{id}?position=1"></a>
<h3 class="base-search-card__title"> Dev Júnior </h3>
<h4 class="base-search-card__subtitle"><a href="#"> Empresa Fictícia Dois </a></h4>
<span class="job-search-card__location"> Mauá, SP </span></div></li>
"""

TARGETS = {"search_terms": ["termo um", "termo dois", "termo três", "termo quatro"]}


def response(status=200, text="ok", headers=None):
    return Mock(status_code=status, text=text, headers=headers or {}, apparent_encoding="utf-8")


class NoWaitTestCase(unittest.TestCase):
    def setUp(self):
        self.sleep = self.enterContext(patch.object(base.time, "sleep"))
        self.get = self.enterContext(patch.object(base.requests, "get"))


class TestPoliteGet(NoWaitTestCase):
    def test_waits_what_the_site_asked_then_retries_once(self):
        self.get.side_effect = [response(429, headers={"Retry-After": "12"}), response(text="página")]
        self.assertEqual(base.polite_get_text("https://x.test"), ("página", None, False))
        self.assertGreaterEqual(self.sleep.call_args.args[0], 12)

    def test_second_429_is_a_refusal(self):
        self.get.return_value = response(429)
        _, err, refused = base.polite_get_text("https://x.test")
        self.assertTrue(refused)
        self.assertIn("429", err)
        self.assertEqual(self.get.call_count, 2)

    def test_does_not_come_back_early_when_the_wait_is_too_long(self):
        self.get.return_value = response(429, headers={"Retry-After": "3600"})
        self.assertTrue(base.polite_get_text("https://x.test")[2])
        self.assertEqual(self.get.call_count, 1)
        self.sleep.assert_not_called()

    def test_forbidden_is_not_retried(self):
        self.get.return_value = response(403)
        self.assertTrue(base.polite_get_text("https://x.test")[2])
        self.assertEqual(self.get.call_count, 1)

    def test_retry_after_formats(self):
        self.assertEqual(base.parse_retry_after("7"), 7)
        self.assertEqual(base.parse_retry_after("Wed, 01 Jan 2020 00:00:00 GMT"), 0)
        self.assertGreater(base.parse_retry_after("Thu, 01 Jan 2099 00:00:00 GMT"), 1000)
        self.assertIsNone(base.parse_retry_after("logo"))
        self.assertIsNone(base.parse_retry_after(None))


class TestPortals(NoWaitTestCase):
    def test_vagas_fields(self):
        job = jobs_portals._parse_vagas_com_br(VAGAS_PAGE)[0]
        self.assertEqual(
            (job.external_id, job.title, job.company_or_org, job.location, job.modality),
            ("1001", "Estágio em TI & Dados", "Empresa Fictícia Um", "Santo André - SP", "Híbrido"),
        )
        self.assertEqual(job.description, "Nível: Estágio. Apoiar o time de TI em regime híbrido")
        self.assertEqual(job.raw_url, "https://www.vagas.com.br/vagas/v1001/exemplo")

    def test_infojobs_fields(self):
        page = INFOJOBS_CARD.format(
            id="2001", company='<a href="/empresa-ficticia">Empresa <span>Fictícia</span></a>',
            city="Osasco - SP", icon="icon-house-and-building", workplace="Híbrido",
        ) + INFOJOBS_CARD.format(
            id="2002", company="Empresa confidencial", city="Todo Brasil", icon="icon-user-home", workplace="Home office",
        )
        first, second = jobs_portals._parse_infojobs(page)
        self.assertEqual(
            (first.external_id, first.title, first.company_or_org, first.location, first.modality, first.salary_text),
            ("2001", "QA Júnior", "Empresa Fictícia", "Osasco - SP", "Híbrido", "R$ 2.000,00"),
        )
        self.assertEqual(first.description, "Sem experiência. Testar um sistema imaginário.")
        self.assertTrue(first.extra["accepts_pcd"])
        self.assertEqual(
            (second.company_or_org, second.location, second.modality), ("Empresa confidencial", "Todo Brasil", "Remoto")
        )

    def test_infojobs_searches_every_term_and_merges_repeats(self):
        card = INFOJOBS_CARD.format(id="2003", company="X", city="Mauá - SP", icon="icon-buildings", workplace="Presencial")
        self.get.return_value = response(text=card)
        items, errors = jobs_portals.collect_infojobs_public(TARGETS)
        self.assertEqual((len(items), errors), (1, []))
        self.assertEqual(self.get.call_count, len(TARGETS["search_terms"]) + len(jobs_portals.ABC_CITIES) + len(jobs_portals.REMOTE_TERMS))
        self.assertIn("palabra=termo+um", self.get.call_args_list[0].args[0])

    def test_challenge_page_stops_the_portal(self):
        self.get.return_value = response(text="<title>Just a moment</title> captcha")
        items, errors = jobs_portals.collect_vagas_com_br(TARGETS)
        self.assertEqual((items, len(errors), self.get.call_count), ([], 1, 1))

    def test_empty_search_is_not_an_error(self):
        self.get.return_value = response(text="<html>nenhuma vaga</html>")
        self.assertEqual(jobs_portals.collect_vagas_com_br(TARGETS), ([], []))

    def test_linkedin_is_capped_and_parsed(self):
        self.get.return_value = response(text=LINKEDIN_PAGE.format(id="3001"))
        items, errors = jobs_portals.collect_linkedin_public(TARGETS)
        self.assertEqual(errors, [])
        self.assertEqual(self.get.call_count, jobs_portals.LINKEDIN_TERMS_PER_RUN)
        self.assertEqual([(i.external_id, i.company_or_org, i.location) for i in items],
                         [("3001", "Empresa Fictícia Dois", "Mauá, SP")])

    def test_linkedin_keeps_what_it_got_and_stops_after_repeated_429(self):
        self.get.side_effect = [response(text=LINKEDIN_PAGE.format(id="3002")), response(429), response(429)]
        items, errors = jobs_portals.collect_linkedin_public(TARGETS)
        self.assertEqual((len(items), len(errors), self.get.call_count), (1, 1, 3))

    def test_indeed_refusal_is_reported_once(self):
        self.get.return_value = response(403)
        items, errors = jobs_portals.collect_indeed_public()
        self.assertEqual((items, len(errors), self.get.call_count), ([], 1, 1))

    def test_one_broken_portal_does_not_hide_the_others(self):
        self.get.return_value = response(text="")
        with patch.object(jobs_portals, "collect_vagas_com_br", side_effect=ValueError("layout")):
            items, errors = jobs_portals.collect_all_portals(TARGETS)
        self.assertEqual(items, [])
        self.assertTrue(any("layout" in e for e in errors))


class TestConcursos(NoWaitTestCase):
    def test_pci_listing_fields_and_closed_notices(self):
        page = pci_card("aberto", "Prefeitura de Vila Inventada") + pci_card("fechado", "Órgão Antigo", dates="Prorrogado até 15/08/2012")
        notices = concursos_ti._parse_pci_listing(page, today=date(2026, 1, 1))
        self.assertEqual(len(notices), 1)
        self.assertEqual((notices[0]["roles"], notices[0]["state"], notices[0]["closes"]), ("Vários Cargos", "SP", "2099-02-20"))

    def test_pci_selection(self):
        role_page = pci_card("ti-sp", "Prefeitura da Estância Turística de Vila Inventada") + pci_card("ti-mg", "Prefeitura de Longe", "MG")
        sudeste = (
            pci_card("ti-sp", "Prefeitura da Estância Turística de Vila Inventada")
            + pci_card("abc", "Prefeitura de Diadema")
            + pci_card("abc-medico", "Prefeitura de Mauá", roles="Médico")
            + pci_card("outra", "Prefeitura de Cidade Qualquer")
        )

        def fake_get(url, **_):
            return response(text=role_page if "/vagas/" in url else sudeste if "sudeste" in url else 'class="ca"')

        self.get.side_effect = fake_get
        items, errors = concursos_ti.collect_pci_concursos()
        self.assertEqual(errors, [])
        found = {i.external_id: i for i in items}
        self.assertEqual(set(found), {"ti-sp", "abc"})
        self.assertEqual(found["ti-sp"].location, "Vila Inventada - SP")
        self.assertEqual(len(found["ti-sp"].extra["it_roles"]), len(concursos_ti.PCI_ROLE_PAGES))
        self.assertEqual(found["abc"].location, "Diadema - SP")
        self.assertFalse(found["abc"].extra["it_role_confirmed"])
        self.assertNotRegex(found["abc"].description, r"\bTI\b")

    def test_pci_reports_a_changed_layout(self):
        self.get.return_value = response(text="<html>novo layout</html>")
        items, errors = concursos_ti.collect_pci_concursos()
        self.assertEqual(items, [])
        self.assertIn("layout", errors[0])

    def test_concursos_no_brasil(self):
        items = concursos_ti._parse_concursos_no_brasil(CNB_PAGE, "Estado de São Paulo")
        self.assertEqual(
            [(i.title, i.company_or_org, i.location, i.extra["planned"]) for i in items],
            [
                ("Banco Central: edital fictício", "Banco Central", "Nacional", False),
                ("Concurso fictício de Diadema", "Prefeitura de Diadema", "Diadema - SP", True),
            ],
        )

    def test_querido_diario(self):
        gazette = {"territory_id": "0", "territory_name": "Diadema", "state_code": "SP", "date": "2099-01-01",
                   "url": "https://example.test/diario.pdf", "excerpts": ["<b>concurso</b> fictício"]}
        self.get.return_value = Mock(status_code=200, json=lambda: {"gazettes": [gazette]})
        items, errors = concursos_ti.collect_querido_diario_ti()
        self.assertEqual((len(items), errors), (1, []))
        self.assertEqual(items[0].location, "Diadema - SP")
        self.assertTrue(self.get.call_args.args[0].startswith("https://api.queridodiario.org.br/"))
        self.assertNotEqual(self.get.call_args.kwargs.get("verify"), False)

    def test_querido_diario_down_is_reported_plainly(self):
        self.get.return_value = Mock(status_code=503)
        items, errors = concursos_ti.collect_querido_diario_ti()
        self.assertEqual(items, [])
        self.assertIn("HTTP 503", errors[0])


if __name__ == "__main__":
    unittest.main()
