"""Platform adapters: only what differs from the common flow in browser_applier."""

from __future__ import annotations

import re

from app.appliers.browser_applier import BaseApplier


class GreenhouseApplier(BaseApplier):
    """Nubank, Stone and others. Form is on the job page and needs no account."""

    platform = "greenhouse"
    hosts = ("greenhouse.io",)
    form_root = "#application-form"


class GupyApplier(BaseApplier):
    platform = "gupy"
    hosts = ("gupy.io",)
    apply_button = 'a[href*="/apply"]'
    login_button = "button#button-signin"


class InfoJobsApplier(BaseApplier):
    platform = "infojobs"
    hosts = ("infojobs.com.br",)
    # The page also has "Candidatar-me" for similar jobs (js_btnApplySimilar): never click those.
    apply_button = ".js_btApplyVacancy"
    apply_click_submits = True


class VagasApplier(BaseApplier):
    platform = "vagas"
    hosts = ("vagas.com.br",)
    apply_button = "a.btn-apply-wrapper"
    apply_click_submits = True


class LinkedInApplier(BaseApplier):
    platform = "linkedin"
    hosts = ("linkedin.com",)
    login_url = "https://www.linkedin.com/login"
    apply_button = "button.jobs-apply-button"
    form_root = ".jobs-easy-apply-modal"
    next_text = re.compile(r"^\s*(avan[cç]ar|pr[oó]xim|revis|next|continue to next|review)", re.I)
    submit_text = re.compile(r"^\s*(enviar candidatura|submit application)", re.I)


class IndeedApplier(BaseApplier):
    platform = "indeed"
    hosts = ("indeed.com",)
    apply_button = "#indeedApplyButton, button[id*='indeedApply']"


ADAPTERS: tuple[type[BaseApplier], ...] = (
    GreenhouseApplier, GupyApplier, InfoJobsApplier, VagasApplier, LinkedInApplier, IndeedApplier,
)


def adapter_for(url: str) -> type[BaseApplier]:
    """Unknown sites get the base applier, which never types anything there."""
    return next((adapter for adapter in ADAPTERS if adapter.owns(url)), BaseApplier)
