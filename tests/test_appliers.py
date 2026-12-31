"""Browser applications against fake pages served on the real hostnames. No request ever reaches the network."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable
from unittest import mock
from urllib.parse import urlparse

from playwright.sync_api import Page, sync_playwright

from app.appliers import apply_worker, browser_applier, form_filler
from app.appliers.apply_worker import APPLYING, QUEUED, ApplyWorker, _Job
from app.appliers.browser_applier import APPLIED, PAUSED, UNCONFIRMED, WAITING, ApplyResult, HumanControl
from app.appliers.form_filler import AnswerBook, match_option
from app.appliers.platforms import (
    BaseApplier, GreenhouseApplier, GupyApplier, InfoJobsApplier, LinkedInApplier, adapter_for,
)
from app.config import load_config
from app.database import Database
from app.security.vault import LocalVault

PERSONAL = {
    "full_name": "ANA FICTICIA DE TESTE", "city": "Cidade Exemplo", "phone": "11 90000-0000",
    "email": "ana@example.com", "linkedin": "linkedin.com/in/ana-ficticia", "github": "github.com/ana-ficticia",
}
SUCCESS = "<h1>Candidatura enviada com sucesso!</h1>"
IJ = "https://www.infojobs.com.br"
IJ_JOB = IJ + "/vaga-ficticia-1.aspx"
GH_JOB = "https://job-boards.greenhouse.io/empresaficticia/jobs/1"
GUPY_JOB = "https://empresaficticia.gupy.io/jobs/1"
GUPY_FORM = "https://empresaficticia.gupy.io/candidates/jobs/1/form"
SIGNIN = "https://login.gupy.io/candidates/signin"


def ping(name: str) -> str:
    """JS that records an action on the fake server."""
    return f"navigator.sendBeacon('/ping/{name}')"


def infojobs_page(on_apply: str, extra: str = "") -> str:
    return f"""<h1>Dev Fictício</h1>{extra}
      <button class="js_btnApplySimilar" onclick="{ping('similar')}">Candidatar-me</button>
      <a class="js_btApplyVacancy" href="#" onclick="{ping('apply')};{on_apply};return false">Candidatar-me</a>
      <button class="js_btnApplySimilar" onclick="{ping('similar')}">Candidatar-me</button>"""


SHOW = "document.body.innerHTML='<h1>Candidatura enviada com sucesso!</h1>'"

GREENHOUSE = """<h1>Dev Fictício</h1><form id="application-form" onsubmit="return false">
<label for="first_name">Primeiro nome*</label><input id="first_name" aria-required="true">
<label for="last_name">Sobrenome*</label><input id="last_name" aria-required="true">
<label for="email">E-mail*</label><input id="email" aria-required="true">
<div class="select"><label id="country-label" for="country">País*</label><div class="select__control">
 <div class="select__value-container"><div class="select__placeholder">Selecione</div>
 <input id="country" role="combobox" aria-labelledby="country-label"></div></div>
 <input required tabindex="-1" aria-hidden="true" value=""></div>
<label for="phone">Telefone*</label><input id="phone" type="tel" aria-required="true">
<div class="select"><label id="loc-label" for="candidate-location">Localização (cidade)</label><div class="select__control">
 <div class="select__value-container"><input id="candidate-location" role="combobox" aria-labelledby="loc-label"></div></div>
 <input required tabindex="-1" aria-hidden="true" value=""></div>
<div role="group" aria-labelledby="up"><div id="up">Currículo*</div><label for="resume">Anexar</label>
 <input id="resume" type="file" style="position:absolute;width:1px;height:1px;opacity:0"></div>
<div role="group"><label for="cover_letter">Anexar</label><input id="cover_letter" type="file"></div>
<fieldset><legend>Como nos conheceu?*</legend>
 <label><input type="checkbox" name="question_1[]" required>Site</label>
 <label><input type="checkbox" name="question_1[]" required>Amigos</label></fieldset>
CPF_FIELD EXTRA
<button type="submit" id="send">Enviar inscrição</button></form>
<script>
const LISTS = {country: ['Brasil +55', 'Portugal +351'], 'candidate-location': ['Cidade Exemplo, Estado Exemplo, Brasil', 'Outra Cidade']};
for (const id in LISTS) {
  const box = document.getElementById(id), root = box.closest('.select');
  const close = () => root.querySelectorAll('[role=option]').forEach(o => o.remove());
  box.addEventListener('input', () => { close(); if (!box.value) return;
    setTimeout(() => LISTS[id].filter(t => t.startsWith(box.value)).forEach(t => {
      const o = document.createElement('div'); o.setAttribute('role', 'option'); o.textContent = t;
      o.onclick = () => { close(); box.value = ''; root.querySelector('input[aria-hidden]').remove();
        const v = document.createElement('div'); v.className = 'select__single-value'; v.textContent = t;
        box.parentElement.prepend(v); };
      root.append(o); }), 60); });
}
document.getElementById('send').onclick = () => {
  const q = i => document.getElementById(i);
  fetch('/ping/submit', {method: 'POST', body: JSON.stringify({
    first: q('first_name').value, last: q('last_name').value, email: q('email').value, phone: q('phone').value,
    resume: q('resume').files[0]?.name, cover: q('cover_letter').files.length, cpf: q('cpf')?.value,
    company: q('company')?.value, picked: [...document.querySelectorAll('.select__single-value')].map(e => e.textContent)})});
  ON_SEND
};
</script>"""


def greenhouse(cpf: bool = False, extra: str = "", on_send: str = SHOW) -> str:
    field = '<label for="cpf">Informe seu CPF*</label><input id="cpf" required>' if cpf else ""
    return GREENHOUSE.replace("CPF_FIELD", field).replace("EXTRA", extra).replace("ON_SEND", on_send)


class BrowserCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Pages answer instantly here, so waits are shortened.
        real_wait = Page.wait_for_timeout
        cls.patches = [
            mock.patch.object(Page, "wait_for_timeout", lambda page, ms: real_wait(page, max(20, ms / 12))),
            mock.patch.object(browser_applier, "_CONFIRM_SECONDS", 0.8),
            mock.patch.object(browser_applier, "_LOGIN_SECONDS", 0.8),
            mock.patch.object(browser_applier, "_FORM_SECONDS", 0.8),
            mock.patch.object(form_filler, "_UPLOAD_MS", 50),
        ]
        for patch in cls.patches:
            patch.start()
            cls.addClassCleanup(patch.stop)
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "data").mkdir()
        self.cfg = replace(
            load_config(self.tmp), root_dir=self.tmp, data_dir=self.tmp / "data", apply_mode="semi_auto",
            human_wait_minutes=0.1,
        )
        self.db = Database(self.tmp / "data" / "test.db")
        self.vault = LocalVault(self.tmp / "data" / "vault")
        self.pdf = self.tmp / "cv.pdf"
        self.pdf.write_bytes(b"%PDF-1.4 ficticio")
        self.pages: dict[str, str] = {}
        self.pings: list[str] = []
        self.bodies: dict[str, Any] = {}
        self.messages: list[str] = []
        self.user: list[Callable[[], None]] = []
        self.control = HumanControl()
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route("**/*", self._serve)
        self.page = self.context.new_page()

    def _serve(self, route: Any) -> None:
        url = route.request.url
        path = urlparse(url).path
        if path.startswith("/ping/"):
            name = path.rsplit("/", 1)[-1]
            self.pings.append(name)
            self.bodies[name] = route.request.post_data
            route.fulfill(status=204)
            return
        body = self.pages.get(url.split("?")[0].split("#")[0])
        if body is None:
            route.abort()
        else:
            route.fulfill(body=f"<!doctype html><meta charset=utf-8>{body}", content_type="text/html; charset=utf-8")

    def _notified(self, text: str, waiting: int | None) -> None:
        self.messages.append(text)
        if waiting is not None:
            # Each wait consumes one scripted user action; without one the user cancels.
            (self.user.pop(0) if self.user else self.control.cancel.set)()

    def apply(self, url: str, mode: str = "semi_auto", wait: float | None = None) -> ApplyResult:
        opp_id, _ = self.db.upsert_opportunity(make_record(url))
        self.opp = self.db.get_opportunity(opp_id)
        cfg = replace(self.cfg, apply_mode=mode, human_wait_minutes=self.cfg.human_wait_minutes if wait is None else wait)
        worker = ApplyWorker(cfg, self.db, self.vault, self._notified)
        result = worker.drive(self.page, _Job(self.opp, self.pdf, PERSONAL, self.control))
        try:
            self.page.wait_for_timeout(300)
        except Exception:
            pass
        return result

    def answers(self, *rows: tuple[str, str]) -> None:
        data = {"answers": [{"match": m, "answer": a} for m, a in rows]}
        (self.tmp / "data" / "application_answers.json").write_text(json.dumps(data), encoding="utf-8")

    def know_greenhouse(self) -> None:
        self.answers(("^pais", "Brasil"), ("^localizacao", "Cidade Exemplo"), ("conheceu", "Site"), ("cpf", "000"))

    def go_on(self) -> None:
        self.control.resume.set()


def make_record(url: str, n: int = 1) -> dict[str, Any]:
    return {
        "dedup_hash": f"h{n}{url}", "source": "ficticia", "external_id": str(n), "kind": "vaga", "category": "TI",
        "title": "Dev Fictício", "company_or_org": "Empresa Fictícia", "location": "", "modality": "",
        "salary_text": "", "summary": "", "description": "", "raw_url": url,
    }


class SubmitTests(BrowserCase):
    def test_infojobs_clicks_only_the_job_button_once(self) -> None:
        self.pages[IJ_JOB] = infojobs_page(SHOW)
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED)
        self.assertEqual(self.pings, ["apply"])

    def test_wording_already_on_page_is_not_a_confirmation(self) -> None:
        self.pages[IJ_JOB] = infojobs_page("", "<p>Candidatura enviada: acompanhe pelo app</p>")
        self.user = [self.go_on]
        self.assertEqual(self.apply(IJ_JOB).status, UNCONFIRMED)
        self.assertEqual(self.pings, ["apply"])

    def test_wording_on_the_next_form_step_is_not_a_confirmation(self) -> None:
        self.pages[GUPY_JOB] = '<a href="/candidates/jobs/1/apply">Candidatar-se</a>'
        self.pages["https://empresaficticia.gupy.io/candidates/jobs/1/apply"] = (
            f'<ol><li>Dados</li><li>Candidatura enviada</li></ol><button onclick="{ping("submit")}">Finalizar candidatura</button>'
        )
        self.user = [self.go_on]
        self.assertEqual(self.apply(GUPY_JOB).status, UNCONFIRMED)
        self.assertEqual(self.pings, ["submit"])

    def test_questions_after_infojobs_click(self) -> None:
        form = f"document.body.innerHTML='<p>Candidatura enviada é a última etapa</p><button id=s>Enviar candidatura</button>';s.onclick=()=>{{{ping('submit').replace(chr(39), '&quot;')};document.body.innerText=`Candidatura enviada`}}"
        self.pages[IJ_JOB] = infojobs_page(form)
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED)
        self.assertEqual(self.pings, ["apply", "submit"])

    def test_submit_without_confirmation_is_never_retried(self) -> None:
        self.know_greenhouse()
        self.pages[GH_JOB] = greenhouse(on_send="")
        for ending in (self.go_on, lambda: self.control.cancel.set(), lambda: self.page.close()):
            self.control = HumanControl()
            self.pings.clear()
            self.user = [ending]
            self.page = self.context.new_page()
            self.assertEqual(self.apply(GH_JOB).status, UNCONFIRMED)
            self.assertEqual(self.pings, ["submit"])

    def test_already_applied_needs_the_button_to_be_gone(self) -> None:
        self.pages[IJ_JOB] = "<p>Você já se candidatou a esta vaga</p>"
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED)
        self.pages[IJ_JOB] = infojobs_page(SHOW, "<p>Outra vaga: você já se candidatou</p>")
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED)
        self.assertEqual(self.pings, ["apply"])

    def test_assisted_mode_never_submits(self) -> None:
        self.know_greenhouse()
        self.pages[GH_JOB] = greenhouse()
        self.pages[IJ_JOB] = infojobs_page(SHOW)
        for url in (GH_JOB, IJ_JOB):
            self.control = HumanControl()
            self.user = [self.control.cancel.set]
            self.assertEqual(self.apply(url, "assisted").status, PAUSED)
        self.assertEqual(self.pings, [])
        self.assertEqual(self.page.locator(".js_btApplyVacancy").count(), 1)

    def test_assisted_user_sends_by_hand(self) -> None:
        self.know_greenhouse()
        self.pages[GH_JOB] = greenhouse()
        self.user = [lambda: self.page.evaluate("document.getElementById('send').click()")]
        self.assertEqual(self.apply(GH_JOB, "assisted").status, APPLIED)

    def test_cancel_before_submit(self) -> None:
        self.pages[IJ_JOB] = infojobs_page(SHOW)
        self.control.cancel.set()
        self.assertEqual(self.apply(IJ_JOB).status, PAUSED)
        self.assertEqual(self.pings, [])


class LoginTests(BrowserCase):
    def setUp(self) -> None:
        super().setUp()
        for service in ("infojobs", "gupy"):
            self.vault.set_credentials(service, "ana@example.com", "senha-ficticia")

    def infojobs_login(self, accept: bool) -> None:
        self.pages[IJ_JOB] = f"""<div id=r></div><script>
          if (localStorage.in) r.innerHTML = `{infojobs_page(SHOW)}`;
          else r.innerHTML = `{infojobs_page("location='/candidate/login'")}`;</script>"""
        after = "localStorage.in=1;location='/home'" if accept else "err.innerText='Senha incorreta'"
        self.pages[IJ + "/home"] = "<h1>Minha área</h1>"
        self.pages[IJ + "/candidate/login"] = f"""<input name="email" id="newsletter_user" type="checkbox">
          <form onsubmit="step();return false"><input type="email" id="em"><input id="pw" type="password" hidden>
          <p id="err"></p><button>Entrar</button></form><script>
          function step() {{
            if (pw.hidden) {{ fetch('/ping/email', {{method:'POST', body: em.value}}); setTimeout(() => {{pw.hidden = false}}, 150); return; }}
            fetch('/ping/password', {{method:'POST', body: pw.value}}); setTimeout(() => {{ {after} }}, 60); }}</script>"""

    def test_two_step_login_then_apply(self) -> None:
        self.infojobs_login(True)
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED, self.messages)
        self.assertEqual(self.pings, ["apply", "email", "password", "apply"])
        self.assertEqual((self.bodies["email"], self.bodies["password"]), ("ana@example.com", "senha-ficticia"))

    def test_rejected_login_goes_to_the_user_once(self) -> None:
        self.infojobs_login(False)
        self.assertEqual(self.apply(IJ_JOB).status, PAUSED)
        self.assertEqual(self.pings.count("password"), 1)
        self.assertIn("não foi aceito", self.messages[0])

    def test_user_logs_in_when_the_vault_is_empty(self) -> None:
        self.vault.delete_credentials("infojobs")
        self.infojobs_login(True)
        self.user = [lambda: self.page.evaluate("localStorage.in=1;location='/home'")]
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED, self.messages)
        self.assertEqual(self.pings, ["apply", "apply"])

    def test_gupy_login_and_form(self) -> None:
        self.pages[GUPY_JOB] = f'<a href="{SIGNIN}">x</a><a href="{SIGNIN}?next=/apply">Candidatar-se</a>'
        self.pages[SIGNIN] = f"""<input name="username"><input name="password" type="password">
          <button id="button-signin" type="button" onclick="{ping('login')};location='{GUPY_FORM}'">Acessar</button>"""
        self.pages[GUPY_FORM] = f"""<button onclick="{ping('submit')};document.body.innerText='Candidatura enviada'">Finalizar candidatura</button>"""
        self.assertEqual(self.apply(GUPY_JOB).status, APPLIED, self.messages)
        self.assertEqual(self.pings, ["login", "submit"])

    def test_nothing_is_typed_on_lookalike_or_signup_pages(self) -> None:
        form = f"""<form><input type="email" oninput="{ping('typed')}"><input type="password" oninput="{ping('typed')}">
          PW2<button>Entrar</button></form>"""
        for url in (
            "https://www.infojobs.com.br.evil.com/login", "https://evil-gupy.io/candidates/signin",
            "http://www.infojobs.com.br/login",
        ):
            with self.subTest(url):
                self.pages[url] = form.replace("PW2", "")
                self.control = HumanControl()
                self.assertEqual(self.apply(url).status, PAUSED)
        signup = "https://empresaficticia.gupy.io/candidates/signup"
        self.pages[signup] = form.replace("PW2", f'<input type="password" oninput="{ping("typed")}">')
        self.control = HumanControl()
        self.assertEqual(self.apply(signup).status, PAUSED)
        self.assertNotIn("typed", self.pings)

    def test_hosts(self) -> None:
        for url in (
            "https://infojobs.com.br.evil.com/", "https://evil-gupy.io/", "http://www.infojobs.com.br/",
            "https://www.infojobs.com.br@evil.com/", "https://gupy.io.evil.com/",
        ):
            self.assertIs(adapter_for(url), BaseApplier, url)
        self.assertIs(adapter_for("https://login.gupy.io/x"), GupyApplier)


class GateTests(BrowserCase):
    CAPTCHA = '<iframe id="cap" style="width:304px;height:78px" src="https://www.google.com/recaptcha/api2/{}"></iframe>'

    def test_visible_captcha_pauses_and_continues_alone(self) -> None:
        self.pages[IJ_JOB] = infojobs_page(SHOW, self.CAPTCHA.format("anchor?size=normal"))
        self.user = [lambda: self.page.evaluate("document.getElementById('cap').remove()")]
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED)
        self.assertIn("CAPTCHA", self.messages[0])
        history = [a["status"] for a in self.db.get_opportunity(self.opp["id"])["applications"]]
        self.assertEqual(history, [APPLYING, WAITING])

    def test_captcha_after_submit_does_not_eat_the_confirmation_time(self) -> None:
        cap = self.CAPTCHA.format("bframe").replace('"', "&quot;")
        self.pages[IJ_JOB] = infojobs_page(f"document.body.innerHTML=`{cap}`")
        late = "setTimeout(() => {document.body.innerHTML='...'; setTimeout(() => {%s}, 400)}, 1200)" % SHOW
        self.user = [lambda: self.page.evaluate(late)]
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED, self.messages)
        self.assertEqual((self.pings, len(self.messages)), (["apply"], 1))

    def test_invisible_badge_does_not_pause(self) -> None:
        self.pages[IJ_JOB] = infojobs_page(SHOW, self.CAPTCHA.format("anchor?size=invisible"))
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED)
        self.assertEqual(self.messages, [])

    def test_turnstile_in_closed_shadow_root(self) -> None:
        self.pages["https://challenges.cloudflare.com/t"] = "x"
        self.pages[IJ_JOB] = infojobs_page(SHOW, """<div id="w"></div><script>
          w.attachShadow({mode:'closed'}).innerHTML='<iframe style="width:300px;height:65px" src="https://challenges.cloudflare.com/t"></iframe>'</script>""")
        self.user = [lambda: self.page.evaluate("document.getElementById('w').remove()")]
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED)
        self.assertEqual(len(self.messages), 1)

    def test_two_factor_code(self) -> None:
        self.pages[IJ_JOB] = infojobs_page(SHOW, '<input id="c" autocomplete="one-time-code">')
        self.user = [lambda: self.page.evaluate("document.getElementById('c').remove()")]
        self.assertEqual(self.apply(IJ_JOB).status, APPLIED)
        self.assertIn("2FA", self.messages[0])

    def test_ordinary_addresses_and_titles_are_not_challenges(self) -> None:
        url = IJ + "/vaga-challenge-captcha-1"
        self.pages[url] = "<title>Analista de verificação de segurança</title>" + infojobs_page(SHOW)
        self.assertEqual(self.apply(url).status, APPLIED)
        self.assertEqual(self.messages, [])

    def test_timeout_and_closed_window(self) -> None:
        self.pages[IJ_JOB] = infojobs_page(SHOW, self.CAPTCHA.format("anchor"))
        self.user = [lambda: None]
        result = self.apply(IJ_JOB, wait=0.01)
        self.assertEqual(result.status, PAUSED)
        self.assertIn("Tempo esgotado", result.notes)
        self.user = [lambda: self.page.close()]
        result = self.apply(IJ_JOB)
        self.assertEqual(result.status, PAUSED)
        self.assertIn("fechada", result.notes)
        self.assertEqual(self.pings, [])


class FormTests(BrowserCase):
    def test_greenhouse_full_form(self) -> None:
        self.know_greenhouse()
        self.pages[GH_JOB] = greenhouse(extra='<label for="company">Nome da empresa atual</label><input id="company">')
        self.assertEqual(self.apply(GH_JOB).status, APPLIED, self.messages)
        sent = json.loads(self.bodies["submit"])
        self.assertEqual((sent["first"], sent["last"]), ("Ana", "Ficticia de Teste"))
        self.assertEqual((sent["email"], sent["phone"]), (PERSONAL["email"], PERSONAL["phone"]))
        self.assertEqual((sent["resume"], sent["cover"], sent["company"]), ("cv.pdf", 0, ""))
        self.assertEqual(sent["picked"], ["Brasil +55", "Cidade Exemplo, Estado Exemplo, Brasil"])
        self.assertEqual(self.pings, ["submit"])

    def test_unknown_required_questions_go_to_the_user(self) -> None:
        self.answers(("cpf", "00000000000"))
        self.pages[GH_JOB] = greenhouse(cpf=True)
        self.assertEqual(self.apply(GH_JOB).status, PAUSED)
        for label in ("CPF", "País", "Localização", "Como nos conheceu"):
            self.assertIn(label, self.messages[0])
        self.assertNotIn("Primeiro nome", self.messages[0])
        self.assertEqual(self.page.input_value("#cpf"), "")
        self.assertEqual(self.pings, [])

    def test_user_answers_then_run_submits_once(self) -> None:
        self.know_greenhouse()
        self.pages[GH_JOB] = greenhouse(cpf=True)

        def answer() -> None:
            self.page.fill("#cpf", "resposta do usuário")
            self.go_on()

        self.user = [answer]
        self.assertEqual(self.apply(GH_JOB).status, APPLIED)
        self.assertEqual(self.pings, ["submit"])

    def test_continue_without_answering_does_not_submit(self) -> None:
        self.know_greenhouse()
        self.pages[GH_JOB] = greenhouse(cpf=True)
        self.user = [self.go_on, self.go_on]
        self.assertEqual(self.apply(GH_JOB).status, UNCONFIRMED)
        self.assertEqual(self.pings, [])

    def test_bank_data_stops_with_alert(self) -> None:
        self.know_greenhouse()
        for extra in (
            '<label for="b">Número do cartão</label><input id="b">', '<input name="cvv" placeholder="123">',
            '<label for="b">Dados bancários</label><input id="b">', '<label for="b">Chave Pix</label><input id="b">',
        ):
            with self.subTest(extra):
                self.pages[GH_JOB] = greenhouse(extra=extra)
                result = self.apply(GH_JOB)
                self.assertEqual(result.status, PAUSED)
                self.assertIn("ALERTA", result.notes)
                self.assertEqual(self.page.input_value("#first_name"), "")
        self.pages[GH_JOB] = greenhouse(extra='<label for="b">Experiência com conta corrente?</label><input id="b">')
        self.assertEqual(self.apply(GH_JOB).status, APPLIED)

    def test_answer_book(self) -> None:
        book = AnswerBook(PERSONAL)
        self.assertEqual(book.resolve("Nome *"), "Ana")
        self.assertEqual(book.resolve("Nome", has_last_name_field=False), "Ana Ficticia de Teste")
        self.assertEqual(book.resolve("LinkedIn Profile"), "https://linkedin.com/in/ana-ficticia")
        for label in ("Nome da empresa atual", "Nome da mãe", "E-mail do gestor", "CPF", "Senha", "Pretensão salarial"):
            self.assertIsNone(book.resolve(label), label)
        self.assertIsNone(match_option([{"id": "1", "label": "Sim, tenho"}, {"id": "2", "label": "Sim, mas não"}], "Sim"))


class NavigationTests(BrowserCase):
    def test_unknown_site_gets_nothing_typed(self) -> None:
        site = "https://carreiras.empresa-ficticia.example/vaga"
        self.pages[site] = f'<label>Nome<input oninput="{ping("typed")}"></label><button onclick="{ping("submit")}">Enviar candidatura</button>'
        self.pages[IJ_JOB] = infojobs_page(f"location='{site}'")
        self.assertEqual(self.apply(IJ_JOB).status, PAUSED)
        self.assertEqual(self.pings, ["apply"])
        self.assertIn("carreiras.empresa-ficticia.example", self.messages[0])

    def test_handoff_to_known_platform(self) -> None:
        self.know_greenhouse()
        self.pages[GH_JOB] = greenhouse()
        for move in (f"location='{GH_JOB}'", f"window.open('{GH_JOB}')"):
            with self.subTest(move):
                self.pings.clear()
                self.pages[IJ_JOB] = infojobs_page(move)
                self.assertEqual(self.apply(IJ_JOB).status, APPLIED, self.messages)
                self.assertEqual(self.pings, ["apply", "submit"])

    def test_bouncing_between_sites_does_not_click_twice(self) -> None:
        self.pages[IJ_JOB] = infojobs_page(f"location='{GUPY_JOB}'")
        self.pages[GUPY_JOB] = f'<a href="{IJ_JOB}?/apply">Candidatar-se</a>'
        self.assertNotEqual(self.apply(IJ_JOB).status, APPLIED)
        self.assertEqual(self.pings, ["apply"])

    def test_page_without_application_form_is_not_filled(self) -> None:
        self.pages[IJ_JOB] = infojobs_page("", f'<input type="email" name="newsletter" oninput="{ping("typed")}">')
        self.user = [self.go_on]
        self.assertEqual(self.apply(IJ_JOB).status, UNCONFIRMED)
        self.assertEqual(self.pings, ["apply"])


class WorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cfg = replace(load_config(self.tmp), data_dir=self.tmp, apply_mode="semi_auto")
        self.db = Database(self.tmp / "test.db")
        self.worker = ApplyWorker(self.cfg, self.db, LocalVault(self.tmp / "vault"), mock.Mock(side_effect=OSError))
        self.opps = []
        for n in range(3):
            opp_id, _ = self.db.upsert_opportunity(make_record(f"{IJ}/vaga-{n}", n))
            self.opps.append(self.db.get_opportunity(opp_id))

    def status(self, i: int) -> str:
        return self.db.get_opportunity(self.opps[i]["id"])["status"]

    def wait_idle(self) -> None:
        deadline = time.monotonic() + 10
        while self.worker._controls and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(self.worker._controls)

    def test_one_at_a_time_no_duplicates_and_survives_errors(self) -> None:
        running, peak, gate = [], [], threading.Event()

        def fake(job: _Job) -> ApplyResult:
            running.append(job)
            peak.append(len(running))
            gate.wait(5)
            running.remove(job)
            if job.opp["id"] == self.opps[0]["id"]:
                raise RuntimeError("falha")
            return ApplyResult(APPLIED, "ok")

        with mock.patch.object(self.worker, "_apply", fake):
            self.assertTrue(all(self.worker.enqueue(o, self.tmp / "x.pdf", PERSONAL) for o in self.opps))
            self.assertFalse(self.worker.enqueue(self.opps[0], self.tmp / "x.pdf", PERSONAL))
            self.assertTrue(self.worker.cancel(self.opps[2]["id"]))
            gate.set()
            self.wait_idle()
        self.assertEqual(max(peak), 1)
        self.assertEqual([self.status(i) for i in range(3)], [UNCONFIRMED, APPLIED, PAUSED])
        self.assertTrue(self.worker._thread.is_alive())
        self.assertFalse(self.worker.resume(self.opps[0]["id"]))

    def test_database_hiccup_still_ends_in_a_final_state(self) -> None:
        real, failures = self.worker._set, [1, 1]

        def flaky(opp: dict[str, Any], status: str, notes: str) -> None:
            if status == APPLIED and failures:
                failures.pop()
                raise OSError("locked")
            real(opp, status, notes)

        with mock.patch.object(self.worker, "_apply", return_value=ApplyResult(APPLIED, "ok")), \
                mock.patch.object(self.worker, "_set", flaky), mock.patch.object(apply_worker.time, "sleep"):
            self.worker.enqueue(self.opps[0], self.tmp / "x.pdf", PERSONAL)
            deadline = time.monotonic() + 10
            while self.worker._controls and time.monotonic() < deadline:
                threading.Event().wait(0.02)
        self.assertEqual(self.status(0), APPLIED)

    def test_failed_enqueue_can_be_tried_again(self) -> None:
        with mock.patch.object(self.worker, "_set", side_effect=OSError), self.assertRaises(OSError):
            self.worker.enqueue(self.opps[0], self.tmp / "x.pdf", PERSONAL)
        self.assertFalse(self.worker._controls)

    def test_recover_interrupted(self) -> None:
        for opp, status in zip(self.opps, (QUEUED, APPLYING, WAITING)):
            self.db.update_status(opp["id"], status)
        self.worker.recover_interrupted()
        self.assertEqual([self.status(i) for i in range(3)], [PAUSED, UNCONFIRMED, UNCONFIRMED])

    def test_invalid_answers_file_is_retryable(self) -> None:
        (self.tmp / "application_answers.json").write_text("{", encoding="utf-8")
        result = self.worker.drive(mock.Mock(), _Job(self.opps[0], self.tmp / "x.pdf", PERSONAL, HumanControl()))
        self.assertEqual(result.status, PAUSED)

    def test_login_paths(self) -> None:
        self.assertIsNone(GreenhouseApplier.login_path.search("/authentic/jobs/1"))
        self.assertTrue(InfoJobsApplier.login_path.search("/candidate/login.xhtml"))
        self.assertTrue(LinkedInApplier.login_path.search("/uas/login-submit"))


if __name__ == "__main__":
    unittest.main()
