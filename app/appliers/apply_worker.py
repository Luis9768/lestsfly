"""Background queue that runs one browser application at a time and reports its progress."""

from __future__ import annotations

import html
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app.appliers.browser_applier import (
    PAUSED, UNCONFIRMED, WAITING, ApplyResult, Handoff, HumanControl, StopApplication,
)
from app.appliers.form_filler import AnswerBook
from app.appliers.platforms import adapter_for
from app.config import AppConfig
from app.database import Database
from app.security.vault import LocalVault

QUEUED = "QUEUED"
APPLYING = "APPLYING"
ACTIVE = (QUEUED, APPLYING, WAITING)


@dataclass
class _Job:
    opp: dict[str, Any]
    resume_pdf: Path
    personal: dict[str, str]
    control: HumanControl


class ApplyWorker:
    def __init__(
        self,
        cfg: AppConfig,
        db: Database,
        vault: LocalVault,
        send_message: Callable[[str, int | None], None],
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.vault = vault
        self.send_message = send_message
        self._queue: queue.Queue[_Job] = queue.Queue()
        self._controls: dict[int, HumanControl] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    # ---- called from the panel / Telegram -----------------------------------------------

    def enqueue(self, opp: dict[str, Any], resume_pdf: Path, personal: dict[str, str]) -> bool:
        with self._lock:
            if opp["id"] in self._controls:
                return False
            control = HumanControl()
            self._set(opp, QUEUED, "Na fila: o Chrome vai abrir sozinho para esta vaga.")
            self._controls[opp["id"]] = control
            self._queue.put(_Job(opp, resume_pdf, personal, control))
            if not self._thread or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, daemon=True, name="apply-worker")
                self._thread.start()
        return True

    def resume(self, opp_id: int) -> bool:
        control = self._controls.get(opp_id)
        if control:
            control.resume.set()
        return control is not None

    def cancel(self, opp_id: int) -> bool:
        control = self._controls.get(opp_id)
        if control:
            control.cancel.set()
        return control is not None

    def recover_interrupted(self) -> None:
        """After a restart nothing is running. A half-done application may have been sent, so never retry it."""
        for status in ACTIVE:
            for opp in self.db.list_opportunities(status=status, limit=1000):
                if status == QUEUED:
                    self._set(opp, PAUSED, "O sistema foi fechado antes de começar. Aprove de novo para tentar.")
                else:
                    self._set(opp, UNCONFIRMED, "O sistema foi fechado no meio. Confira no portal se foi enviada.")

    # ---- worker thread ------------------------------------------------------------------

    def _set(self, opp: dict[str, Any], status: str, notes: str) -> None:
        self.db.log_application(opp["id"], opp["source"], self.cfg.apply_mode, status, notes)
        self.db.update_status(opp["id"], status)

    def _tell(self, opp: dict[str, Any], text: str, waiting: bool = False) -> None:
        title = html.escape(opp["title"])
        try:
            self.send_message(f"<b>#{opp['id']} {title}</b>\n{html.escape(text)}", opp["id"] if waiting else None)
        except Exception:
            pass  # A failed notification must not stop the application; the panel shows the same status.

    def _loop(self) -> None:
        while True:
            job = self._queue.get()
            try:
                if job.control.cancel.is_set():
                    result = ApplyResult(PAUSED, "Cancelada por você.")
                else:
                    self._set(job.opp, APPLYING, "Abrindo a vaga no Chrome.")
                    result = self._apply(job)
            except Exception as exc:
                result = ApplyResult(UNCONFIRMED, f"Erro inesperado; confira no portal ({type(exc).__name__}).")
            # Only accept the job again after its final status is stored.
            self._store_final(job.opp, result)
            with self._lock:
                self._controls.pop(job.opp["id"], None)
            self._tell(job.opp, f"{result.status}: {result.notes}")

    def _store_final(self, opp: dict[str, Any], result: ApplyResult) -> None:
        for attempt in range(5):
            try:
                self._set(opp, result.status, result.notes)
                return
            except Exception:
                time.sleep(attempt)
        # Still APPLYING/WAITING in the database: recover_interrupted settles it on the next start.

    def _launch(self, playwright: Any) -> Any:
        profile = self.cfg.data_dir / "browser_profiles" / "candidaturas"
        profile.mkdir(parents=True, exist_ok=True)
        options = {"headless": False, "locale": "pt-BR", "no_viewport": True}
        try:
            return playwright.chromium.launch_persistent_context(str(profile), channel="chrome", **options)
        except Exception:
            return playwright.chromium.launch_persistent_context(str(profile), **options)

    def _apply(self, job: _Job) -> ApplyResult:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            return ApplyResult(PAUSED, "Playwright não instalado. Rode com o Python da pasta .venv.")

        result: ApplyResult | None = None
        try:
            with sync_playwright() as playwright:
                try:
                    context = self._launch(playwright)
                except Exception:
                    return ApplyResult(
                        PAUSED, "Não consegui abrir o Chrome. Feche outra janela da automação e tente de novo."
                    )
                try:
                    result = self.drive(context.pages[0] if context.pages else context.new_page(), job)
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except Exception:
            if result is None:
                raise
            # Shutting the browser down failed, but the outcome is already known.
        return result

    def drive(self, page: Any, job: _Job) -> ApplyResult:
        """Run the right adapter, following the job if it moves to another known platform."""

        def on_wait(reason: str) -> None:
            self._set(job.opp, WAITING, reason)
            self._tell(job.opp, reason, waiting=True)

        try:
            book = AnswerBook(job.personal, self.cfg.data_dir / "application_answers.json")
        except Exception as exc:
            return ApplyResult(PAUSED, f"O arquivo application_answers.json está inválido ({type(exc).__name__}).")

        def build(url: str, target: Any) -> Any:
            return adapter_for(url)(
                page=target,
                opp=job.opp,
                resume_pdf=job.resume_pdf,
                book=book,
                credentials=self.vault.get_credentials,
                control=job.control,
                notify=on_wait,
                on_resume=lambda: self._set(job.opp, APPLYING, "Continuando a candidatura."),
                auto_submit=self.cfg.apply_mode == "semi_auto",
                human_wait_seconds=self.cfg.human_wait_minutes * 60,
            )

        try:
            applier = build(job.opp["raw_url"], page)
        except ValueError:
            return ApplyResult(PAUSED, "O link da vaga é inválido.")
        visited = {applier.platform}
        opened = False
        for _ in range(3):
            try:
                result = applier.run(opened)
            except Handoff as move:
                # Going back to a platform already tried could click its apply button a second time.
                if adapter_for(move.page.url).platform in visited:
                    break
                applier = build(move.page.url, move.page)
                visited.add(applier.platform)
                opened = True
                continue
            except StopApplication as stop:
                result = self._interrupted(applier, str(stop))
            except Exception as exc:
                closed = applier.page.is_closed()
                reason = "A janela do navegador foi fechada." if closed else f"Parei por um erro na página ({type(exc).__name__})."
                result = self._interrupted(applier, reason)
            self._screenshot(applier.page, job.resume_pdf.parent)
            return result
        return ApplyResult(PAUSED, "A vaga ficou pulando entre sites. Abra o link original.")

    @staticmethod
    def _interrupted(applier: Any, reason: str) -> ApplyResult:
        if applier.submitted:
            return ApplyResult(UNCONFIRMED, f"{reason} Pode ter sido enviada: confira no portal.")
        return ApplyResult(PAUSED, reason)

    @staticmethod
    def _screenshot(page: Any, folder: Path) -> None:
        try:
            page.screenshot(path=str(folder / "ultima_tela.png"), timeout=8000)
        except Exception:
            pass
