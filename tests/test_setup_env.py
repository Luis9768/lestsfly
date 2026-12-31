"""Interactive .env setup and the example answers file. No network, no real .env."""

import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

import setup_env
from app.appliers.form_filler import AnswerBook, normalize
from app.config import _load_dotenv

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "123456:SEGREDO_segredo_segredo_segredo"
CODE = "radar-100000"


def reply(result=None, status=200):
    ok = status == 200
    return SimpleNamespace(ok=ok, status_code=status, json=lambda: {"ok": ok, "result": result})


def message(text, chat_id=777, kind="private"):
    chat = {"id": chat_id, "type": kind, "first_name": "Ana", "last_name": "Teste"}
    return {"update_id": 1, "message": {"text": text, "chat": chat}}


class TestSetup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = Path(tmp.name) / ".env"
        self.requests = []

    def run_setup(self, secrets_typed, answers=(), updates=(), get_me=None):
        def post(url, json, timeout):
            self.requests.append((url.rsplit("/", 1)[1], json))
            if url.endswith("/getMe"):
                if isinstance(get_me, Exception):
                    raise get_me
                return get_me or reply({"username": "meu_bot"})
            return reply(list(updates))

        out = io.StringIO()
        with (
            patch("setup_env.requests.post", side_effect=post),
            patch("setup_env.getpass.getpass", side_effect=list(secrets_typed)),
            patch("builtins.input", side_effect=list(answers)) as asked,
            patch("setup_env.secrets.randbelow", return_value=0),
            patch("setup_env.time.sleep"),
            contextlib.redirect_stdout(out),
        ):
            setup_env.run(self.env)
        return out.getvalue() + "".join(call.args[0] for call in asked.call_args_list)

    def loaded(self):
        with patch.dict(os.environ, {}, clear=True):
            _load_dotenv(self.env)
            return dict(os.environ)

    def test_full_setup_preserves_other_lines_and_hides_secrets(self):
        self.env.write_text("# meu comentario\nWEB_PORT=4000\nTELEGRAM_BOT_TOKEN=\nOUTRA=x=y\n", encoding="utf-8")
        output = self.run_setup([TOKEN, "chave-gemini", ""], ["", "s"], [message(CODE)])
        text = self.env.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# meu comentario\nWEB_PORT=4000\nTELEGRAM_BOT_TOKEN="))
        self.assertEqual(text.count("TELEGRAM_BOT_TOKEN"), 1)
        self.assertEqual(
            self.loaded(),
            {
                "WEB_PORT": "4000", "TELEGRAM_BOT_TOKEN": TOKEN, "OUTRA": "x=y",
                "TELEGRAM_CHAT_ID": "777", "GEMINI_API_KEY": "chave-gemini",
            },
        )
        self.assertIn("Ana Teste", output)
        self.assertNotIn(TOKEN, output)
        self.assertNotIn("chave-gemini", output)

    def test_pending_clicks_are_not_discarded_while_looking_for_the_chat(self):
        self.run_setup([TOKEN, "", ""], ["", "s"], [message(CODE)])
        asked = [payload for method, payload in self.requests if method == "getUpdates"]
        self.assertTrue(asked)
        for payload in asked:
            self.assertEqual(payload, {"allowed_updates": ["message"]})

    def test_blank_keeps_everything(self):
        before = f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID=5\nOPENAI_API_KEY=abc\n"
        self.env.write_text(before, encoding="utf-8")
        self.run_setup(["", "", ""], [""])
        self.assertEqual(self.env.read_text(encoding="utf-8"), before)

    def test_skipping_all_creates_no_file(self):
        self.run_setup(["", "", ""])
        self.assertFalse(self.env.exists())
        self.assertEqual(self.requests, [])

    def test_new_file_starts_from_the_example(self):
        example = self.env.with_name(".env.example")
        example.write_text((ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
        self.run_setup(["", "", "chave"])
        values = self.loaded()
        self.assertEqual(values["OPENAI_API_KEY"], "chave")
        self.assertEqual(values["HUMAN_WAIT_MINUTES"], "30")
        self.assertEqual((values["NOTIFY_MODE"], values["DIGEST_HOUR"]), ("digest", "18"))

    def test_rejected_or_unreachable_token_is_not_saved_or_printed(self):
        leak = requests.ConnectionError(f"https://api.telegram.org/bot{TOKEN}/getMe")
        for failure in (reply(status=401), leak):
            output = self.run_setup([TOKEN, "", "", ""], get_me=failure)
            self.assertFalse(self.env.exists())
            self.assertNotIn(TOKEN, output)

    def test_only_a_private_chat_with_the_code_is_accepted(self):
        self.assertIsNone(setup_env.find_chat([message("oi"), message(CODE, kind="group")], CODE))
        self.assertEqual(setup_env.find_chat([message(CODE, 9), message("oi")], CODE)["id"], 9)

    def test_refusing_the_chat_does_not_save_it(self):
        self.run_setup([TOKEN, "", ""], ["", "n", "p"], [message(CODE)])
        self.assertNotIn("TELEGRAM_CHAT_ID", self.loaded())

    def test_paste_garbage_is_asked_again(self):
        output = self.run_setup(["\x16", "", "", ""])
        self.assertIn("botão direito", output)
        self.assertFalse(self.env.exists())


class TestExampleAnswers(unittest.TestCase):
    def setUp(self):
        self.path = ROOT / "data" / "application_answers.example.json"
        self.rows = json.loads(self.path.read_text(encoding="utf-8"))["answers"]

    def test_claims_nothing(self):
        self.assertTrue(all(row["answer"] == "" for row in self.rows))
        self.assertIsNone(AnswerBook({}, self.path).resolve("Pretensão salarial"))

    def test_patterns_find_common_questions(self):
        questions = {
            "Qual a sua pretensão salarial?*": 0, "Salário atual": 1, "Quando você pode começar?": 2,
            "Disponibilidade para viagens": 3, "Modelo de trabalho": 8, "Qual é o seu nível de inglês?": 10,
            "Escolaridade": 12, "Como você ficou sabendo da vaga?": 14,
        }
        for question, expected in questions.items():
            first = next((i for i, r in enumerate(self.rows) if re.search(r["match"], normalize(question))), None)
            self.assertEqual(first, expected, question)

    def test_patterns_do_not_take_over_contact_fields(self):
        for label in ("Nome", "Nome completo", "E-mail", "Telefone", "LinkedIn", "GitHub", "CPF", "RG", "Senha"):
            for row in self.rows:
                self.assertIsNone(re.search(row["match"], normalize(label)), label)


if __name__ == "__main__":
    unittest.main()
