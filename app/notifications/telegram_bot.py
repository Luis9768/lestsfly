"""Telegram Bot integration for 1-click opportunity approval and alerts."""

from __future__ import annotations

import html
import logging
import re
from typing import Any, Callable
from urllib.parse import urlparse

import requests

from app.config import AppConfig

log = logging.getLogger(__name__)
# At DEBUG level urllib3 logs request paths, and Telegram paths contain the bot token.
logging.getLogger("urllib3").setLevel(logging.INFO)

MAX_MESSAGE = 4096
DIGEST_SIZE = 10
_CALLBACK = re.compile(r"(approve|ignore|continue|cancel):([0-9]{1,15})")
_ACKNOWLEDGEMENTS = {
    "approve": "Recebido! Preparando seu currículo...",
    "ignore": "Recebido!",
    "continue": "Recebido! Continuando...",
    "cancel": "Recebido! Cancelando...",
}

Button = dict[str, str]


def _esc(value: Any, limit: int = 300) -> str:
    """Shorten before escaping, so an HTML entity is never cut in half."""
    text = " ".join(str(value or "").split())
    return html.escape(text if len(text) <= limit else text[: limit - 1].rstrip() + "…")


def _risk_lines(opp: dict[str, Any], limit: int = 200) -> list[str]:
    """Escaped lines describing the scam check; empty when nothing was flagged."""
    risk = (opp.get("extra") or {}).get("risk") or {}
    level = risk.get("level", "ok")
    if level == "ok":
        return []
    title = "🚨 <b>Risco alto de golpe</b>" if level == "alto" else "⚠️ <b>Atenção</b>"
    return [title, *(f"• {_esc(reason, limit)}" for reason in (risk.get("reasons") or [])[:6])]


def _url_button(text: str, url: Any) -> list[Button]:
    """A link button, or nothing: Telegram rejects the whole message over one invalid URL."""
    url = str(url or "").strip()
    try:
        parsed = urlparse(url)
        valid = parsed.scheme in ("http", "https") and "." in (parsed.hostname or "")
    except ValueError:
        valid = False
    if not valid or len(url) > 1500 or re.search(r"\s", url):
        return []
    return [{"text": text, "url": url}]


class TelegramNotifier:
    """Sends opportunity summary cards with 1-click inline buttons and processes callbacks."""

    def __init__(self, cfg: AppConfig) -> None:
        self.token = cfg.telegram_bot_token
        self.chat_id = cfg.telegram_chat_id
        self.enabled = bool(self.token and self.chat_id)
        self.base_url = f"https://api.telegram.org/bot{self.token}" if self.token else ""
        self._offset = 0
        self._last_failure = ""
        self._last_sent = ""

    # ---- HTTP -----------------------------------------------------------------------------

    def _call(self, method: str, payload: dict[str, Any], timeout: int = 12) -> tuple[Any, int]:
        """Return (result, HTTP status); result is None on failure and status is 0 without a response."""
        status = 0
        try:
            resp = requests.post(f"{self.base_url}/{method}", json=payload, timeout=timeout)
            status = resp.status_code
            body = resp.json()
            if resp.ok and body.get("ok"):
                self._last_failure = ""
                return body.get("result"), status
            failure = f"{method}: HTTP {status}"
        except Exception as exc:
            # Only the type: the text of a requests error includes the URL, and so the token.
            failure = f"{method}: {type(exc).__name__}"
        if failure != self._last_failure:
            self._last_failure = failure
            log.warning("Telegram falhou em %s", failure)
        return None, status

    def _send(self, text: str, rows: list[list[Button]] | None = None) -> bool:
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        rows = [row for row in rows or [] if row]
        if rows:
            payload["reply_markup"] = {"inline_keyboard": rows}
        result, status = self._call("sendMessage", payload)
        if result is None and status == 400 and any("url" in b for row in rows for b in row):
            # Telegram may still dislike a scraped link; the message matters more than its link.
            without_links = [[b for b in row if "url" not in b] for row in rows]
            payload["reply_markup"] = {"inline_keyboard": [row for row in without_links if row]}
            result, _ = self._call("sendMessage", payload)
        return result is not None

    # ---- messages -------------------------------------------------------------------------

    def send_opportunity_card(self, opp: dict[str, Any]) -> bool:
        if not self.enabled:
            return False

        kind_tag = "CONCURSO TI" if opp["kind"] == "concurso" else "VAGA TI"
        bank_tag = " · 🏦 BANCO" if opp.get("is_bank") else ""
        lines = [
            f"<b>[{kind_tag} · {_esc(opp['category'], 60)}{bank_tag}]</b>",
            f"<b>{_esc(opp['title'], 200)}</b>",
            f"🏢 {_esc(opp['company_or_org'], 120)}",
            f"📍 {_esc(opp['location'], 120)} ({_esc(opp['modality'], 40)})",
            f"💰 {_esc(opp['salary_text'], 120)}",
            f"🎯 Aderência: <b>{int(opp.get('match_score') or 0)}%</b>",
        ]
        risk = _risk_lines(opp)
        if risk:
            lines += ["", *risk]
        lines += ["", _esc(opp["summary"], 900)]
        return self._send(
            "\n".join(lines),
            [
                [
                    {"text": "✅ Aprovar", "callback_data": f"approve:{opp['id']}"},
                    {"text": "❌ Ignorar", "callback_data": f"ignore:{opp['id']}"},
                ],
                _url_button("🔗 Abrir link original", opp.get("raw_url")),
            ],
        )

    def send_digest(self, opps: list[dict[str, Any]], total: int) -> bool:
        """One message with up to 10 jobs, best first, each with its own row of buttons."""
        if not self.enabled or not opps:
            return False
        shown = sorted(opps, key=lambda opp: -int(opp.get("match_score") or 0))[:DIGEST_SIZE]
        # Every listed job must fit, because the caller marks them all as notified.
        for limit in (90, 60, 40, 20, 12):
            text = self._digest_text(shown, total, limit)
            if len(text) <= MAX_MESSAGE:
                break
        rows = [
            [
                {"text": f"✅ Aprovar {n}", "callback_data": f"approve:{opp['id']}"},
                {"text": f"❌ Ignorar {n}", "callback_data": f"ignore:{opp['id']}"},
                *_url_button(f"🔗 Abrir {n}", opp.get("raw_url")),
            ]
            for n, opp in enumerate(shown, 1)
        ]
        return self._send(text, rows)

    @staticmethod
    def _digest_text(shown: list[dict[str, Any]], total: int, limit: int) -> str:
        blocks = ["📋 <b>Resumo do dia</b>"]
        for n, opp in enumerate(shown, 1):
            lines = [
                f"<b>{n}. {_esc(opp['title'], limit)}</b>",
                f"🏢 {_esc(opp['company_or_org'], limit)}",
                f"📍 {_esc(opp['location'], limit)} · 🎯 {int(opp.get('match_score') or 0)}%",
            ]
            risk = _risk_lines(opp, limit)
            if risk:
                lines.append(" ".join(risk[:2]))
            blocks.append("\n".join(lines))
        remaining = total - len(shown)
        if remaining > 0:
            blocks.append(f"Mais {remaining} no painel do computador.")
        return "\n\n".join(blocks)

    def send_status_message(self, message: str) -> None:
        """Send ready-made Telegram HTML."""
        if self.enabled and self._send(message):
            self._last_sent = message

    def send_waiting_message(self, message: str, opp_id: int) -> None:
        """Send ready-made Telegram HTML asking the user to act in the Chrome window on the PC."""
        if not self.enabled:
            return
        self._send(
            message,
            [
                [
                    {"text": "Já resolvi, continuar", "callback_data": f"continue:{opp_id}"},
                    {"text": "Cancelar", "callback_data": f"cancel:{opp_id}"},
                ]
            ],
        )

    # ---- button clicks --------------------------------------------------------------------

    def poll_callbacks_once(
        self,
        on_approve: Callable[[int], str],
        on_ignore: Callable[[int], str],
        on_continue: Callable[[int], str],
        on_cancel: Callable[[int], str],
    ) -> int:
        """Fetch and handle pending Telegram inline-button clicks. Never raises."""
        if not self.enabled:
            return 0
        updates, _ = self._call("getUpdates", self._updates_request(timeout=10), timeout=15)
        if not isinstance(updates, list) or not updates:
            return 0

        ids = [u["update_id"] for u in updates if isinstance(u, dict) and isinstance(u.get("update_id"), int)]
        self._offset = max([self._offset, *(i + 1 for i in ids)])

        clicks: list[tuple[str, int]] = []
        for update in updates:
            try:
                click = self._accept_click(update)
            except Exception as exc:
                log.warning("Clique do Telegram ignorado (%s)", type(exc).__name__)
                continue
            if click:
                clicks.append(click)
        if not clicks:
            return 0

        # Tell Telegram these are done before acting: if the PC stops halfway, an approval
        # must not be replayed on restart. Newer clicks returned here come again next time.
        self._call("getUpdates", {**self._updates_request(timeout=0), "limit": 1})

        handlers = {"approve": on_approve, "ignore": on_ignore, "continue": on_continue, "cancel": on_cancel}
        for action, opp_id in clicks:
            self._last_sent = ""
            try:
                result = html.escape(str(handlers[action](opp_id))[:3000])
            except Exception as exc:
                log.warning("Erro ao processar %s #%s (%s)", action, opp_id, type(exc).__name__)
                result = f"Deu erro ao processar a oportunidade #{opp_id}. Confira no painel do computador."
            # Approving already reports its own outcome through send_status_message.
            if result not in self._last_sent:
                self.send_status_message(result)
        return len(clicks)

    def _updates_request(self, timeout: int) -> dict[str, Any]:
        return {"offset": self._offset, "timeout": timeout, "allowed_updates": ["callback_query"]}

    def _accept_click(self, update: dict[str, Any]) -> tuple[str, int] | None:
        """Check who clicked and stop the button's spinner; the action itself runs later."""
        callback = update.get("callback_query")
        if not callback:
            return None
        chat = ((callback.get("message") or {}).get("chat") or {}).get("id")
        # Approving submits real applications: only the configured chat may do it.
        sender = (callback.get("from") or {}).get("id")
        if chat is None or str(chat) != str(self.chat_id) or str(sender) != str(self.chat_id):
            log.warning("Clique do Telegram ignorado: veio de outra conversa")
            return None
        match = _CALLBACK.fullmatch(str(callback.get("data") or ""))
        notice = _ACKNOWLEDGEMENTS[match[1]] if match else "Não reconheci este botão."
        self._call("answerCallbackQuery", {"callback_query_id": callback.get("id"), "text": notice}, timeout=8)
        return (match[1], int(match[2])) if match else None
