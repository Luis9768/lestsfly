"""Telegram notifier: security of button clicks, escaping, limits and token privacy. No network."""

import html
import re
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import requests

from app.notifications.telegram_bot import TelegramNotifier

TOKEN = "123456:SEGREDO_segredo_segredo_segredo"
CHAT = "777"


def reply(result=True, status=200):
    ok = status == 200
    body = {"ok": True, "result": result} if ok else {"ok": False, "description": "erro"}
    return SimpleNamespace(ok=ok, status_code=status, json=lambda: body)


def click(update_id, data, chat=777, sender=777):
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb{update_id}", "data": data, "from": {"id": sender}, "message": {"chat": {"id": chat}},
        },
    }


def job(opp_id=1, **changes):
    return {
        "id": opp_id, "kind": "vaga", "category": "Desenvolvimento", "title": "Dev Júnior", "is_bank": False,
        "company_or_org": "ACME", "location": "São Paulo", "modality": "Remoto", "salary_text": "R$ 1",
        "summary": "Resumo", "match_score": 70, "raw_url": "https://acme.gupy.io/job/1", "extra": {}, **changes,
    }


class TelegramCase(unittest.TestCase):
    def setUp(self):
        self.bot = TelegramNotifier(SimpleNamespace(telegram_bot_token=TOKEN, telegram_chat_id=CHAT))
        self.calls = []
        self.updates = []
        self.respond = lambda method, payload: reply()
        patcher = patch("app.notifications.telegram_bot.requests.post", side_effect=self._post)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _post(self, url, json, timeout):
        method = url.rsplit("/", 1)[1]
        self.calls.append((method, json))
        if method == "getUpdates":
            return reply([u for u in self.updates if u.get("update_id", 0) >= json["offset"]])
        return self.respond(method, json)

    def sent(self):
        return [payload for method, payload in self.calls if method == "sendMessage"]

    def buttons(self, payload):
        return [b for row in payload.get("reply_markup", {}).get("inline_keyboard", []) for b in row]

    def poll(self, handler=None):
        self.handled = []

        def make(action):
            def run(opp_id):
                self.calls.append(("handler", (action, opp_id)))
                self.handled.append((action, opp_id))
                return handler(opp_id) if handler else f"feito {action}"
            return run

        return self.bot.poll_callbacks_once(
            on_approve=make("approve"), on_ignore=make("ignore"),
            on_continue=make("continue"), on_cancel=make("cancel"),
        )


class TestClicks(TelegramCase):
    def test_four_actions_reach_their_handlers(self):
        self.updates = [click(i, f"{a}:{i}") for i, a in enumerate(("approve", "ignore", "continue", "cancel"), 1)]
        self.assertEqual(self.poll(), 4)
        self.assertEqual(self.handled, [("approve", 1), ("ignore", 2), ("continue", 3), ("cancel", 4)])

    def test_other_chats_and_missing_message_are_rejected(self):
        no_message = click(2, "approve:2")
        del no_message["callback_query"]["message"]
        self.updates = [click(1, "approve:1", chat=666), no_message, click(3, "approve:3", sender=666)]
        self.assertEqual(self.poll(), 0)
        self.assertEqual(self.handled, [])
        self.assertNotIn("answerCallbackQuery", [m for m, _ in self.calls])

    def test_answers_and_confirms_before_working_then_sends_escaped_result(self):
        self.updates = [click(5, "approve:9")]
        self.poll(lambda _: "site <b>x</b> & cia")
        self.assertEqual(
            [m for m, _ in self.calls],
            ["getUpdates", "answerCallbackQuery", "getUpdates", "handler", "sendMessage"],
        )
        self.assertEqual(self.calls[2][1]["offset"], 6)
        self.assertEqual(self.sent()[0]["text"], "site &lt;b&gt;x&lt;/b&gt; &amp; cia")

    def test_result_already_reported_by_the_handler_is_not_repeated(self):
        self.updates = [click(1, "approve:1")]

        def approve(_):
            self.bot.send_status_message("📄 <b>Vaga</b>\nna fila &amp; pronta")
            return "na fila & pronta"

        self.poll(approve)
        self.assertEqual(len(self.sent()), 1)

    def test_bad_updates_and_failing_handler_do_not_stop_or_repeat(self):
        self.updates = [
            {"update_id": 1, "callback_query": "lixo"}, click(2, "approve:abc"), click(3, "apagar:1"),
            click(4, "approve:4"), click(5, "ignore:5"),
        ]

        def handler(opp_id):
            if opp_id == 4:
                raise RuntimeError(f"falhou {TOKEN}")
            return "ok"

        with self.assertLogs("app.notifications.telegram_bot") as logs:
            self.assertEqual(self.poll(handler), 2)
        self.assertEqual(self.handled, [("approve", 4), ("ignore", 5)])
        self.assertNotIn(TOKEN, "".join(logs.output) + str(self.sent()))
        self.assertEqual(self.poll(handler), 0)

    def test_token_never_logged_on_network_error(self):
        error = requests.ConnectionError(f"https://api.telegram.org/bot{TOKEN}/getUpdates")
        with patch("app.notifications.telegram_bot.requests.post", side_effect=error):
            with self.assertLogs("app.notifications.telegram_bot") as logs:
                self.assertEqual(self.poll(), 0)
                self.assertFalse(self.bot.send_opportunity_card(job()))
        self.assertNotIn(TOKEN, "".join(logs.output))


class TestMessages(TelegramCase):
    def test_card_escapes_and_shows_risk(self):
        risk = {"level": "alto", "reasons": ["Site <estranho>"]}
        self.assertTrue(self.bot.send_opportunity_card(job(title="<script>&", extra={"risk": risk})))
        text = self.sent()[0]["text"]
        self.assertIn("&lt;script&gt;&amp;", text)
        self.assertIn("Risco alto", text)
        self.assertIn("Site &lt;estranho&gt;", text)

    def test_card_without_risk_or_with_ok_shows_no_warning(self):
        self.bot.send_opportunity_card(job())
        self.bot.send_opportunity_card(job(extra={"risk": {"level": "ok", "reasons": []}}))
        for payload in self.sent():
            self.assertNotRegex(payload["text"], "⚠️|🚨")

    def test_only_web_links_become_buttons(self):
        for url in ("javascript:alert(1)", "tg://x", "", None, "http://[ruim", "https://a b.com"):
            self.calls.clear()
            self.assertTrue(self.bot.send_opportunity_card(job(raw_url=url)))
            self.assertFalse([b for b in self.buttons(self.sent()[0]) if "url" in b], url)

    def test_link_refused_by_telegram_does_not_lose_the_message(self):
        self.respond = lambda _, p: reply(status=400) if any("url" in b for b in self.buttons(p)) else reply()
        with self.assertLogs("app.notifications.telegram_bot"):
            self.assertTrue(self.bot.send_opportunity_card(job()))
        self.assertEqual(len(self.buttons(self.sent()[-1])), 2)

    def test_waiting_message_buttons(self):
        self.bot.send_waiting_message("<b>CAPTCHA</b>", 42)
        self.assertEqual(
            [(b["text"], b["callback_data"]) for b in self.buttons(self.sent()[0])],
            [("Já resolvi, continuar", "continue:42"), ("Cancelar", "cancel:42")],
        )

    def test_disabled_sends_nothing(self):
        self.bot = TelegramNotifier(SimpleNamespace(telegram_bot_token="", telegram_chat_id=""))
        self.bot.send_waiting_message("oi", 1)
        self.bot.send_status_message("oi")
        self.assertFalse(self.bot.send_digest([job()], 1))
        self.assertFalse(self.bot.send_opportunity_card(job()))
        self.assertEqual(self.poll(), 0)
        self.assertEqual(self.calls, [])


class TestDigest(TelegramCase):
    def test_lists_ten_best_first_with_their_buttons(self):
        jobs = [job(i, title=f"Vaga {i}", match_score=50 + i) for i in range(1, 13)]
        self.assertTrue(self.bot.send_digest(jobs, 25))
        payload = self.sent()[0]
        self.assertIn("<b>1. Vaga 12</b>", payload["text"])
        self.assertIn("<b>10. Vaga 3</b>", payload["text"])
        self.assertIn("Mais 15 no painel", payload["text"])
        rows = payload["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(rows), 10)
        self.assertEqual([b.get("callback_data") for b in rows[0]], ["approve:12", "ignore:12", None])
        self.assertEqual(rows[0][2]["url"], jobs[0]["raw_url"])

    def test_worst_case_fits_without_broken_html(self):
        nasty = "<&\">" * 200
        risk = {"level": "atencao", "reasons": [nasty] * 5}
        jobs = [
            job(i, title=nasty, company_or_org=nasty, location=nasty, extra={"risk": risk}) for i in range(1, 11)
        ]
        self.assertTrue(self.bot.send_digest(jobs, 10))
        payload = self.sent()[0]
        text = payload["text"]
        self.assertLessEqual(len(text), 4096)
        self.assertEqual(text.count("<b>"), text.count("</b>"))
        self.assertFalse(re.search(r"&(?!(amp|lt|gt|quot|#x27);)", text))
        self.assertNotIn("<", html.unescape(re.sub(r"</?b>|&\w+;", "", text)))
        self.assertIn("<b>10. ", text)
        self.assertEqual(sum("callback_data" in b for b in self.buttons(payload)), 20)

    def test_refused_or_empty_is_false(self):
        self.respond = lambda *_: reply(status=500)
        with self.assertLogs("app.notifications.telegram_bot"):
            self.assertFalse(self.bot.send_digest([job()], 1))
        self.assertFalse(self.bot.send_digest([], 0))


if __name__ == "__main__":
    unittest.main()
