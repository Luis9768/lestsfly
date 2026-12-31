"""Browser engine that logs in, fills and submits job applications.

CAPTCHA, 2FA and unknown questions are never bypassed: the window stays open, the user is
notified, and the same session continues from that exact point once the user is done.
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from app.appliers.form_filler import AnswerBook, fill_form, fraud_fields

APPLIED = "APPLIED"
PAUSED = "PAUSED_NEEDS_USER"
WAITING = "WAITING_USER"
UNCONFIRMED = "SUBMIT_UNCONFIRMED"

_MAX_STEPS = 15
_CONFIRM_SECONDS = 20
_LOGIN_SECONDS = 10
_FORM_SECONDS = 10

# Only visible, unsolved challenges count; invisible reCAPTCHA badges are ignored.
_CAPTCHA_JS = r"""
() => {
  const shown = e => {
    const r = e.getBoundingClientRect();
    return r.width > 60 && r.height > 40 && r.bottom > 0 && getComputedStyle(e).visibility !== 'hidden';
  };
  const solved = [...document.querySelectorAll(
    '[name="g-recaptcha-response"],[name="h-captcha-response"],[name="cf-turnstile-response"]'
  )].some(e => e.value);
  return [...document.querySelectorAll('iframe')].some(f => {
    const s = f.src || '';
    if (!shown(f)) return false;
    if (/recaptcha\/.*bframe/.test(s) || /hcaptcha\.com.*frame=challenge/.test(s)) return true;
    if (solved) return false;
    return (/recaptcha\/.*anchor/.test(s) && !/size=invisible/.test(s))
      || /hcaptcha\.com.*frame=checkbox(?!-invisible)/.test(s)
      || /challenges\.cloudflare\.com/.test(s) || /arkoselabs|funcaptcha/.test(s);
  });
}
"""

_CHALLENGE_TITLE = re.compile(r"^\s*(just a moment|um momento|security verification|verifica[cç][aã]o de seguran)", re.I)
_CHALLENGE_URL = re.compile(r"/(checkpoint|challenge|captcha)(/|$)", re.I)
_OTP = (
    'input[autocomplete="one-time-code"]:visible, input[name="otp" i]:visible, input[name^="otp" i]:visible, '
    'input[name$="otp" i]:visible, input[name="pin"]:visible, input[id^="security-input"]:visible'
)
_PASSWORD = 'input[type="password"]:visible'
_TEXT_INPUT = 'input:is([type="email"],[type="text"],[type="tel"],:not([type]))'
_EMAIL = ", ".join(
    f"{_TEXT_INPUT}{match}:visible"
    for match in (
        '[type="email"]', '[autocomplete*="username"]', '[name*="email" i]', '[name*="user" i]', '[id*="user" i]'
    )
)
_SIGNUP_URL = re.compile(r"/(cadastr|register|registro|signup|sign-up|criar|create)", re.I)


@dataclass
class ApplyResult:
    status: str
    notes: str


@dataclass
class HumanControl:
    """Signals sent by the user (panel or Telegram) to a running application."""

    resume: threading.Event = field(default_factory=threading.Event)
    cancel: threading.Event = field(default_factory=threading.Event)


class StopApplication(Exception):
    """The user cancelled, closed the window or did not come back in time."""


class Handoff(Exception):
    """The job continues on another known platform, in the given page."""

    def __init__(self, page: Any) -> None:
        super().__init__(page.url)
        self.page = page


class BaseApplier:
    """Common flow; platforms override only the class attributes that differ."""

    platform = "generic"
    hosts: tuple[str, ...] = ()
    login_url: str | None = None
    login_path = re.compile(r"/(login|signin|sign-in|auth|uas|entrar)(?![a-z0-9])", re.I)
    # Clicked to log in when present; otherwise Enter is pressed in the password field.
    login_button: str | None = None
    apply_button: str | None = None
    # True when the first click on the apply button may already send the application.
    apply_click_submits = False
    form_root: str | None = None
    next_text = re.compile(r"^\s*(pr[oó]xim[oa]|avan[cç]ar|(salvar e )?continuar|next|continue|revisar|review)\s*$", re.I)
    submit_text = re.compile(
        r"^\s*((enviar|finalizar|concluir|confirmar) (minha )?(candidatura|inscri[cç][aã]o)|submit application)\s*$",
        re.I,
    )
    success_text = re.compile(
        r"(candidatura|inscri[cç][aã]o) (foi )?(enviada|realizada|conclu[ií]da|registrada)\b|"
        r"application (was |has been )?(submitted|sent|received)|thank you for applying|"
        r"obrigad[oa] por (se candidatar|sua (candidatura|inscri[cç][aã]o))",
        re.I,
    )
    already_text = re.compile(
        r"(voc[eê] j[aá] (se candidatou|se inscreveu|est[aá] inscrit)|candidatou-se h[aá]|already applied)(?![^.\n]*\?)", re.I
    )

    def __init__(
        self,
        page: Any,
        opp: dict[str, Any],
        resume_pdf: Path,
        book: AnswerBook,
        credentials: Callable[[str], dict[str, str] | None],
        control: HumanControl,
        notify: Callable[[str], None],
        on_resume: Callable[[], None],
        auto_submit: bool,
        human_wait_seconds: float,
    ) -> None:
        self.page = page
        self.opp = opp
        self.resume_pdf = resume_pdf
        self.book = book
        self.credentials = credentials
        self.control = control
        self.notify = notify
        self.on_resume = on_resume
        self.auto_submit = auto_submit
        self.human_wait_seconds = human_wait_seconds
        # True from the moment the application may have been sent.
        self.submitted = False
        self._login_tried = False
        self._apply_clicks = 0
        self._job_url = ""
        self._baseline: Counter[str] = Counter()

    # ---- page state -------------------------------------------------------------------

    @classmethod
    def owns(cls, url: str) -> bool:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and any(host == h or host.endswith("." + h) for h in cls.hosts)

    def frame(self) -> Any:
        return self.page.main_frame

    def _check_cancel(self) -> None:
        # Once it may have been sent, keep looking for the confirmation instead.
        if self.control.cancel.is_set() and not self.submitted:
            raise StopApplication("Cancelada por você.")

    def _check_open(self) -> None:
        if self.page.is_closed():
            raise StopApplication("A janela do navegador foi fechada.")

    def _settle(self, ms: int = 1500) -> None:
        self._check_cancel()
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            self._check_open()
        self.page.wait_for_timeout(ms)
        self._check_cancel()

    def _body(self) -> str:
        try:
            return self.frame().inner_text("body", timeout=5000)
        except Exception:
            return ""

    def _success_lines(self, body: str) -> Counter[str]:
        return Counter(line.strip() for line in body.splitlines() if self.success_text.search(line))

    def _remember_page(self) -> None:
        """Success wording already present before applying must not count as a confirmation."""
        # Not _body(): failing to read the page must stop here, not look like a page without wording.
        self._baseline = self._success_lines(self.frame().inner_text("body", timeout=10000))

    def _succeeded(self) -> bool:
        """New confirmation wording on the platform, with no submit button left on screen."""
        try:
            return (
                self.owns(self.page.url)
                and bool(self._success_lines(self._body()) - self._baseline)
                and not self._button(self.submit_text, enabled=False)
            )
        except Exception:
            return False

    def _wait_success(self, seconds: float, until: Callable[[], bool] = lambda: False) -> bool:
        deadline = time.monotonic() + seconds
        while True:
            if self.clear_gates():
                deadline = time.monotonic() + seconds
            if self._succeeded():
                return True
            if until() or time.monotonic() > deadline:
                return False
            self._settle(1000)

    def _gate(self) -> str | None:
        """Describe the human verification on screen, if any."""
        for _ in range(4):
            try:
                if (
                    self.page.evaluate(_CAPTCHA_JS)
                    or self._turnstile()
                    or _CHALLENGE_TITLE.search(self.page.title())
                    or _CHALLENGE_URL.search(urlparse(self.page.url).path)
                ):
                    return "pediu CAPTCHA/verificação de segurança"
                if self.page.locator(_OTP).count():
                    return "pediu código de verificação (2FA)"
                return None
            except Exception:
                # Usually a navigation in progress: look again instead of assuming it is clear.
                self._check_open()
                self.page.wait_for_timeout(500)
        return None

    def _turnstile(self) -> bool:
        """Cloudflare's widget sits in a closed shadow root, which page scripts cannot see."""
        for frame in self.page.frames:
            if (urlparse(frame.url).hostname or "") != "challenges.cloudflare.com":
                continue
            box = frame.frame_element().bounding_box()
            if box and box["width"] > 60 and box["height"] > 40:
                return not self.page.evaluate(
                    "[...document.querySelectorAll('[name=\"cf-turnstile-response\"]')].some(e => e.value)"
                )
        return False

    def _on_login_page(self) -> bool:
        if self.page.locator(_PASSWORD).count():
            return True
        parsed = urlparse(self.page.url)
        on_login_path = self.login_path.search(parsed.path) or (parsed.hostname or "").startswith("login.")
        return bool(on_login_path and self.page.locator(_EMAIL).count())

    def _button(self, pattern: re.Pattern[str], enabled: bool = True) -> Any | None:
        scope = self.frame()
        if self.form_root:
            scope = scope.locator(self.form_root).last
        for role in ("button", "link"):
            found = scope.get_by_role(role, name=pattern)
            for i in range(found.count()):
                if found.nth(i).is_visible() and (not enabled or found.nth(i).is_enabled()):
                    return found.nth(i)
        return None

    # ---- human hand-off ---------------------------------------------------------------

    def wait_for_user(self, reason: str, done: Callable[[], bool] | None = None) -> None:
        """Notify and hold the window open until `done()` is true or the user presses Continue."""
        self.control.resume.clear()
        self.notify(reason)
        try:
            self.page.bring_to_front()
        except Exception:
            pass
        known_pages = list(self.page.context.pages)
        deadline = time.monotonic() + self.human_wait_seconds
        while time.monotonic() < deadline:
            if self.control.cancel.is_set():
                raise StopApplication("Cancelada por você.")
            if self.control.resume.is_set() or self.page.is_closed():
                # The user may have carried on in a tab that did not exist when the wait began.
                opened = [p for p in self.page.context.pages if p not in known_pages and p.url != "about:blank"]
                if opened:
                    self.page = opened[-1]
            self._check_open()
            if self.control.resume.is_set() or (done and self._is_done(done)):
                self.control.resume.clear()
                self.on_resume()
                self._settle()
                return
            self.page.wait_for_timeout(1000)
        raise StopApplication(f"Tempo esgotado esperando você: {reason}")

    @staticmethod
    def _is_done(done: Callable[[], bool]) -> bool:
        try:
            return done()
        except StopApplication:
            raise
        except Exception:
            return False  # The page is navigating; look again on the next turn.

    def _wait_by_hand(self, reason: str) -> ApplyResult | None:
        """Let the user work on the form. They may send it themselves, so an unclear end is never retried."""
        if not self.submitted:
            self._remember_page()
        before = self._body()
        try:
            self.wait_for_user(reason, done=self._succeeded)
        except StopApplication as stop:
            if self.submitted or self.control.cancel.is_set():
                raise
            if not self.page.is_closed() and (self._has_form() or self._body() == before):
                raise  # The form is still there: nothing was sent.
            return ApplyResult(
                UNCONFIRMED, f"{stop} Se você enviou pela janela, marque como enviada; se não, reabra a vaga."
            )
        return self._applied() if self._succeeded() else None

    def clear_gates(self) -> bool:
        """Wait for the user while a verification is on screen. True when there was one."""
        for attempt in range(5):
            reason = self._gate()
            if not reason:
                return attempt > 0
            self.wait_for_user(
                f"{self.platform} {reason}. Resolva na janela do Chrome aberta no PC; eu continuo sozinho depois.",
                done=lambda: self._gate() is None,
            )
        raise StopApplication("A verificação de segurança continua aparecendo.")

    # ---- login ------------------------------------------------------------------------

    def login_if_needed(self) -> None:
        self.clear_gates()
        if not self._on_login_page():
            return
        creds = self.credentials(self.platform)
        signup = self.page.locator(_PASSWORD).count() > 1 or _SIGNUP_URL.search(urlparse(self.page.url).path)
        # The password is only ever typed on the platform's own HTTPS domain, once per run.
        if creds and not signup and not self._login_tried and self.owns(self.page.url):
            self._login_tried = True
            self._type_login(creds)
            self.clear_gates()
        if self._on_login_page():
            why = (
                "não há login salvo no cofre" if not creds
                else "o login salvo não foi aceito" if self._login_tried
                else "não usei o login salvo nesta página"
            )
            self.wait_for_user(
                f"{self.platform} pediu login ou cadastro e {why}. "
                "Entre (ou crie a conta) na janela do Chrome; eu continuo sozinho depois.",
                # Signing in through Google and the like passes by other hosts: wait until it is back.
                done=lambda: self.owns(self.page.url) and self._gate() is None and not self._on_login_page(),
            )
            self.clear_gates()

    def _type_login(self, creds: dict[str, str]) -> None:
        scope = self.page
        if self.page.locator(_PASSWORD).count():
            form = self.page.locator(_PASSWORD).first.locator("xpath=ancestor::form[1]")
            if form.count():
                scope = form  # Not the newsletter or search box elsewhere on the page.
        if scope.locator(_EMAIL).count():
            scope.locator(_EMAIL).first.fill(creds["username"])
        password = self.page.locator(_PASSWORD)
        if not password.count():
            self.page.locator(_EMAIL).first.press("Enter")
            self._wait_until(lambda: password.count() > 0 or self._gate() is not None)
            self.clear_gates()
        if password.count() == 1 and self.owns(self.page.url):
            password.first.fill(creds["password"])
            button = self.page.locator(self.login_button or "#none").locator("visible=true")
            if button.count():
                button.first.click(timeout=10000)
            else:
                password.first.press("Enter")
            self._wait_until(lambda: self._gate() is not None or not self._on_login_page())
            self._settle()

    def _wait_until(self, done: Callable[[], bool]) -> None:
        deadline = time.monotonic() + _LOGIN_SECONDS
        while True:
            self._settle(700)
            if self._is_done(done) or time.monotonic() > deadline:
                return

    # ---- application flow -------------------------------------------------------------

    def _dismiss_cookies(self) -> None:
        reject = self.page.get_by_role(
            "button", name=re.compile(r"^\s*(rejeitar|recusar|reject|decline|somente necess|apenas necess)", re.I)
        )
        if reject.count() and reject.first.is_visible():
            reject.first.click(timeout=3000)

    def open_job(self) -> None:
        if self.login_url:
            self.page.goto(self.login_url, timeout=45000, wait_until="domcontentloaded")
            self._settle(2500)
            self.login_if_needed()
        self.page.goto(self.opp["raw_url"], timeout=45000, wait_until="domcontentloaded")
        self._settle(2500)
        self.clear_gates()
        try:
            if self.owns(self.page.url):
                self._dismiss_cookies()
        except Exception:
            pass

    def click_apply(self) -> ApplyResult | None:
        """Click the job's apply button and follow it if it opens a new tab. A result ends the run."""
        if not self.apply_button:
            return None
        button = self._apply_control()
        if not button.count():
            if self._on_login_page() or self._has_form():
                return None
            return self._wait_by_hand(
                f"não achei o botão de candidatura em {self.platform} (a vaga pode ter encerrado). "
                "Abra o formulário na janela e clique em Continuar."
            )
        if self.apply_click_submits and not self.auto_submit:
            ended = self._wait_by_hand("tudo pronto: clique em candidatar na janela e depois em Continuar.")
            self.submitted = True
            return ended
        self._check_cancel()
        self._apply_clicks += 1
        self.submitted = self.submitted or self.apply_click_submits
        source = self.page
        before = list(source.context.pages)
        button.first.click(timeout=10000)
        self._settle(2500)
        opened = [p for p in source.context.pages if p not in before]
        if opened and not (self.submitted and self._succeeded()):
            self.page = opened[-1]
            self._settle(2500)
        elif self.submitted:
            self._wait_success(
                _LOGIN_SECONDS, until=lambda: not self.owns(self.page.url) or self._on_login_page() or self._has_form()
            )
        return None

    def _apply_control(self) -> Any:
        return self.frame().locator(self.apply_button).locator("visible=true")

    def _already_applied(self) -> bool:
        """Lists of other jobs carry the same wording, so the job must also have no way to apply."""
        if not self.already_text.search(self._body()) or self._has_form():
            return False
        return not (self.apply_button and self._apply_control().count())

    def run(self, opened: bool = False) -> ApplyResult:
        """Apply to the job. `opened` means the page is already there, coming from another platform."""
        if not opened:
            self.open_job()
        self._leave_if_foreign()
        if self.owns(self.page.url):
            raw = self.opp["raw_url"]
            self._job_url = raw if not opened and self.owns(raw) else self.page.url
            if self._already_applied():
                return ApplyResult(APPLIED, "Você já estava inscrito nesta vaga.")
            self._remember_page()
            ended = self.click_apply()
            if ended:
                return ended

        asked: list[str] = []
        for _ in range(_MAX_STEPS):
            self._check_cancel()
            self.clear_gates()
            self._leave_if_foreign()
            if not self.owns(self.page.url):
                return self._external()
            # Before anything may have been sent, "candidatura enviada" is just a step name or a tip.
            if self.submitted and self._succeeded():
                return self._applied()
            if self._on_login_page():
                ended = self._login_and_return()
                if ended:
                    return ended
                continue

            suspicious = fraud_fields(self.frame())
            if suspicious:
                raise StopApplication(
                    f"ALERTA: o formulário pede {', '.join(suspicious)}. Parei sem preencher; pode ser golpe."
                )
            if self.form_root:
                try:
                    self.frame().locator(self.form_root).last.wait_for(timeout=_FORM_SECONDS * 1000)
                except Exception:
                    break
            if not self._has_form():
                break  # Not an application form: a newsletter or search box must not be filled.
            missing = fill_form(self.frame(), self.book, self.resume_pdf, self.form_root)
            if missing:
                if missing == asked:
                    return self._finish_by_hand("ainda faltam respostas: " + "; ".join(missing[:8]))
                asked = missing
                ended = self._wait_by_hand(
                    "faltam respostas que só você pode dar: "
                    + "; ".join(missing[:8])
                    + ". Preencha na janela do Chrome e clique em Continuar."
                )
                if ended:
                    return ended
                continue

            submit = self._button(self.submit_text)
            if submit:
                return self._submit(submit)
            advance = self._button(self.next_text)
            if not advance:
                break
            self._check_cancel()
            advance.click(timeout=10000)
            self._settle()

        if self.submitted and self._wait_success(_CONFIRM_SECONDS):
            return self._applied()
        return self._finish_by_hand("não reconheci o próximo passo do formulário")

    def _login_and_return(self) -> ApplyResult | None:
        """Log in and get back to the job. The site asked for login instead of taking the application."""
        clicked = self.submitted
        self.submitted = False
        self.login_if_needed()
        self.submitted = clicked  # Some sites finish the application by themselves after the login.
        if clicked and self._wait_success(min(3, _CONFIRM_SECONDS)):
            return self._applied()
        if not self.owns(self.page.url) or self._on_login_page() or self._has_form():
            return None
        if self.apply_button and self._job_url and not self._apply_control().count():
            self.page.goto(self._job_url, timeout=45000, wait_until="domcontentloaded")
            self._settle(2500)
            self.clear_gates()
        if self._already_applied():
            return ApplyResult(APPLIED, "O site mostra que você está inscrito nesta vaga.")
        if self._apply_clicks >= 2:
            return self._finish_by_hand("o site continua pedindo login")
        return self.click_apply()

    def _has_form(self) -> bool:
        return bool(self._button(self.submit_text, enabled=False) or self._button(self.next_text, enabled=False))

    def _leave_if_foreign(self) -> None:
        """Hand over when the job moved to another platform we know."""
        from app.appliers.platforms import adapter_for

        other = adapter_for(self.page.url)
        if other is not BaseApplier and other is not type(self) and not self.owns(self.page.url):
            raise Handoff(self.page)

    def _submit(self, button: Any) -> ApplyResult:
        if not self.auto_submit:
            return self._finish_by_hand("formulário preenchido; revise e envie")
        self._check_cancel()
        self._remember_page()
        # Submit is clicked exactly once: a doubtful result is reported, never retried.
        self.submitted = True
        button.click(timeout=10000)
        if self._wait_success(_CONFIRM_SECONDS):
            return self._applied()
        return self._finish_by_hand("cliquei em enviar, mas o site não confirmou")

    def _finish_by_hand(self, reason: str) -> ApplyResult:
        ended = self._wait_by_hand(f"{reason}. Conclua na janela do Chrome e clique em Continuar.")
        return ended or ApplyResult(
            UNCONFIRMED, "Não vi a confirmação do site. Confira no portal e marque se foi enviada."
        )

    def _external(self) -> ApplyResult:
        host = urlparse(self.page.url).hostname or "site desconhecido"
        self.submitted = False
        return self._finish_by_hand(
            f"a vaga leva para {host}, fora das plataformas conhecidas. Não preenchi nada; "
            "confira se o site é mesmo da empresa antes de informar seus dados"
        )

    def _applied(self) -> ApplyResult:
        return ApplyResult(APPLIED, "Candidatura enviada e confirmada pelo site.")
