"""Panel tests over real HTTP: request origin rules, actions, filters and malformed input."""

import http.client
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from app.config import load_config
from app.orchestrator import RadarOrchestrator
from app.web.server import DASHBOARD_HTML, MAX_BODY_BYTES, create_server

ROOT = Path(__file__).resolve().parents[1]

# load_config never overrides variables that already exist, so real tokens or modes must be blanked here.
SAFE_ENV = {
    "APPLY_MODE": "dry_run", "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": "",
    "GEMINI_API_KEY": "", "OPENAI_API_KEY": "", "WEB_HOST": "127.0.0.1", "WEB_PORT": "3000",
}


class PanelTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="radar_web_"))
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        (self.tmp_dir / "data").mkdir()
        for name in ("master_resume.json", "targets.json"):
            shutil.copy(ROOT / "data" / name, self.tmp_dir / "data" / name)
        with mock.patch.dict(os.environ, SAFE_ENV):
            self.cfg = load_config(self.tmp_dir)
        self.assertEqual(self.cfg.apply_mode, "dry_run")
        self.assertEqual(self.cfg.telegram_bot_token, "")
        self.orch = RadarOrchestrator(self.cfg)
        self.db = self.orch.db

        self.server = create_server(self.orch, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.host = f"127.0.0.1:{self.port}"
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def seed(self, key: str, status: str = "NEW", **fields) -> int:
        opp_id, is_new = self.db.upsert_opportunity({
            "dedup_hash": key, "source": "gupy", "external_id": key, "kind": "vaga",
            "category": "Desenvolvimento", "title": f"Dev {key}", "company_or_org": "Acme",
            "location": "Diadema - SP", "modality": "Remoto", "salary_text": "Não informado",
            "summary": "Resumo", "description": "Java", "match_score": 70,
            "raw_url": f"https://acme.gupy.io/{key}", "status": "NEW", **fields,
        })
        self.assertTrue(is_new)
        if status != "NEW":
            self.db.update_status(opp_id, status)
        return opp_id

    def status(self, opp_id: int) -> str:
        return self.db.get_opportunity(opp_id)["status"]

    def raw(self, method: str, path: str, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request(method, path, body=body, headers={"Host": self.host, **(headers or {})})
            response = conn.getresponse()
            return response.status, response.read(), response.headers
        finally:
            conn.close()

    def get(self, path: str):
        status, body, _ = self.raw("GET", path)
        return status, json.loads(body)

    def post(self, path: str, payload=None, headers=None):
        body = None if payload is None else json.dumps(payload)
        status, raw, _ = self.raw("POST", path, body, headers)
        return status, json.loads(raw)

    def ids(self, name: str) -> list[int]:
        status, items = self.get(f"/api/opportunities?filter={name}")
        self.assertEqual(status, 200)
        return [item["id"] for item in items]


class TestRequestOrigin(PanelTestCase):
    def test_foreign_host_is_rejected(self) -> None:
        opp_id = self.seed("a")
        for host in ("evil.example", f"evil.example:{self.port}", "127.0.0.1", "127.0.0.1:1", f"127.0.0.1.evil.com:{self.port}", ""):
            with self.subTest(host=host):
                self.assertEqual(self.post(f"/api/opportunities/{opp_id}/ignore", headers={"Host": host})[0], 403)
                for path in ("/", "/api/stats", "/api/opportunities"):
                    self.assertEqual(self.raw("GET", path, headers={"Host": host})[0], 403)
        self.assertEqual(self.status(opp_id), "NEW")

    def test_local_names_are_accepted_on_the_bound_port(self) -> None:
        for name in ("127.0.0.1", "localhost", "LOCALHOST", "[::1]"):
            self.assertEqual(self.raw("GET", "/api/stats", headers={"Host": f"{name}:{self.port}"})[0], 200)

    def test_cross_site_posts_never_reach_the_orchestrator(self) -> None:
        opp_id = self.seed("a")
        own = f"http://{self.host}"
        cases = [
            {"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": ""},
            {"Origin": f"https://{self.host}"}, {"Origin": "http://127.0.0.1:1"},
            {"Origin": f"http://localhost:{self.port}"},
            {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
            {"Origin": own, "Sec-Fetch-Site": "cross-site"},
        ]
        names = (
            "approve_opportunity", "ignore_opportunity", "continue_application", "cancel_application",
            "mark_applied", "reopen", "set_stage", "prepare_interview", "refilter_pending", "run_discovery_cycle",
        )
        paths = ["/api/collect", "/api/refilter", "/api/vault"] + [
            f"/api/opportunities/{opp_id}/{action}"
            for action in ("approve", "ignore", "continue", "cancel", "mark_applied", "reopen", "stage", "interview")
        ]
        with mock.patch.multiple(self.orch, **{name: mock.DEFAULT for name in names}) as mocks:
            for headers in cases:
                for path in paths:
                    with self.subTest(headers=headers, path=path):
                        payload = {"service": "gupy", "username": "u", "password": "p", "stage": "enviada"}
                        self.assertEqual(self.post(path, payload, headers)[0], 403)
            for name, method in mocks.items():
                method.assert_not_called()
        self.assertEqual(self.orch.vault.list_services(), [])

    def test_the_panel_itself_is_accepted(self) -> None:
        opp_id = self.seed("a")
        headers = {"Origin": f"http://{self.host}", "Sec-Fetch-Site": "same-origin"}
        status, result = self.post(f"/api/opportunities/{opp_id}/ignore", {}, headers)
        self.assertEqual((status, result["ok"]), (200, True))
        self.assertEqual(self.status(opp_id), "IGNORED")

    def test_page_headers(self) -> None:
        status, body, headers = self.raw("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Radar", body.decode("utf-8"))
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertRegex(headers["Content-Security-Policy"], r"script-src 'sha256-[^']+';")
        self.assertIsNone(headers["Access-Control-Allow-Origin"])


class TestActions(PanelTestCase):
    def test_each_action_calls_its_method_with_an_integer_id(self) -> None:
        methods = {
            "approve": "approve_opportunity", "ignore": "ignore_opportunity", "continue": "continue_application",
            "cancel": "cancel_application", "mark_applied": "mark_applied", "reopen": "reopen",
            "interview": "prepare_interview",
        }
        for action, method in methods.items():
            with self.subTest(action=action), mock.patch.object(self.orch, method, return_value={"ok": True}) as call:
                self.assertEqual(self.post(f"/api/opportunities/7/{action}"), (200, {"ok": True}))
                call.assert_called_once_with(7)

    def test_refilter(self) -> None:
        opp_id = self.seed("cozinha", title="Auxiliar de Cozinha", description="Preparar refeições")
        status, result = self.post("/api/refilter")
        self.assertEqual((status, result["filtered"]), (200, 1))
        self.assertEqual(self.status(opp_id), "FILTERED")
        self.assertEqual(self.ids("filtered"), [opp_id])

    def test_approving_a_concurso_saves_it_and_serves_the_reminder(self) -> None:
        opp_id = self.seed("edital", kind="concurso", title="Analista de TI")
        status, result = self.post(f"/api/opportunities/{opp_id}/approve")
        self.assertEqual((status, result["ok"]), (200, True))
        self.assertEqual(self.status(opp_id), "SAVED_RADAR")
        status, body, headers = self.raw("GET", "/api/output-file?path=" + urllib.parse.quote(result["ics_path"]))
        self.assertEqual(status, 200)
        self.assertIn(b"BEGIN:VCALENDAR", body)
        self.assertEqual(headers.get_content_type(), "text/calendar")

    def test_unconfirmed_can_be_marked_or_reopened(self) -> None:
        opp_id = self.seed("a", "SUBMIT_UNCONFIRMED")
        self.assertFalse(self.post(f"/api/opportunities/{opp_id}/approve")[1]["ok"])
        self.assertTrue(self.post(f"/api/opportunities/{opp_id}/mark_applied")[1]["ok"])
        self.assertEqual(self.status(opp_id), "APPLIED")
        self.assertTrue(self.post(f"/api/opportunities/{opp_id}/reopen")[1]["ok"])
        self.assertEqual(self.status(opp_id), "PAUSED_NEEDS_USER")

    def test_continue_and_cancel_without_a_running_application(self) -> None:
        opp_id = self.seed("a", "WAITING_USER")
        for action in ("continue", "cancel"):
            status, result = self.post(f"/api/opportunities/{opp_id}/{action}")
            self.assertEqual((status, result["ok"]), (200, False))

    def test_stage_tracking_and_interview_document(self) -> None:
        opp_id = self.seed("a", "APPLIED")
        url = f"/api/opportunities/{opp_id}/stage"
        self.assertTrue(self.post(url, {"stage": "visualizada"})[1]["ok"])
        self.assertFalse(self.post(url, {"stage": "contratada"})[1]["ok"])
        self.assertEqual(self.db.get_opportunity(opp_id)["stage"], "visualizada")

        self.assertTrue(self.post(f"/api/opportunities/{opp_id}/interview")[1]["ok"])
        item = self.get("/api/opportunities?filter=applications")[1][0]
        self.assertEqual(item["stage"], "visualizada")
        path = urllib.parse.quote(item["documents"]["interview"])
        status, body, headers = self.raw("GET", f"/api/output-file?path={path}")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/plain; charset=utf-8"))
        self.assertTrue(body.decode("utf-8").strip())

    def test_stage_is_refused_before_applying(self) -> None:
        opp_id = self.seed("a")
        self.assertFalse(self.post(f"/api/opportunities/{opp_id}/stage", {"stage": "enviada"})[1]["ok"])

    def test_internal_error_is_reported_without_details(self) -> None:
        with (
            mock.patch.object(self.orch, "approve_opportunity", side_effect=RuntimeError("segredo-123")),
            mock.patch("sys.stderr") as stderr,
        ):
            status, body, _ = self.raw("POST", "/api/opportunities/1/approve")
        self.assertEqual(status, 500)
        self.assertNotIn(b"segredo-123", body)
        self.assertNotIn("segredo-123", str(stderr.mock_calls))


class TestFilters(PanelTestCase):
    def test_each_filter_returns_only_its_statuses(self) -> None:
        statuses = (
            "NEW", "NOTIFIED", "APPROVED", "QUEUED", "APPLYING", "WAITING_USER", "PAUSED_NEEDS_USER",
            "SUBMIT_UNCONFIRMED", "APPLIED", "SAVED_RADAR", "IGNORED", "FILTERED", "DUPLICATE",
        )
        bank = {s: self.seed(f"b-{s}", s, is_bank=True) for s in statuses}
        exam = {s: self.seed(f"c-{s}", s, kind="concurso") for s in statuses}

        def both(*names: str) -> set[int]:
            return {group[name] for group in (bank, exam) for name in names}

        attention = ("WAITING_USER", "SUBMIT_UNCONFIRMED", "PAUSED_NEEDS_USER")
        hidden = {"FILTERED", "IGNORED", "DUPLICATE"}
        expected = {
            "pending": both("NEW", "NOTIFIED"),
            "attention": both(*attention),
            "processed": both(*attention, "APPROVED", "QUEUED", "APPLYING", "APPLIED", "SAVED_RADAR"),
            "applications": both("APPLIED"),
            "filtered": both("FILTERED"),
            "banks": {bank[s] for s in statuses if s not in hidden},
            "concursos": {exam[s] for s in statuses if s not in hidden},
            "all": both(*statuses) - both("FILTERED", "DUPLICATE"),
        }
        for name, ids in expected.items():
            with self.subTest(filter=name):
                found = self.ids(name)
                self.assertEqual(set(found), ids)
                self.assertEqual(len(found), len(ids))

    def test_many_hidden_rows_do_not_push_out_the_visible_ones(self) -> None:
        for index in range(230):
            self.seed(f"x{index}", "FILTERED" if index % 2 else "IGNORED", match_score=99, is_bank=True)
        low = self.seed("low", match_score=1)
        better = self.seed("better", match_score=2)
        bank = self.seed("bank", match_score=1, is_bank=True)
        self.assertEqual(self.ids("pending"), [bank, better, low])
        self.assertEqual(self.ids("banks"), [bank])
        self.assertEqual(len(self.ids("filtered")), 115)
        self.assertTrue({low, better, bank} <= set(self.ids("all")))

    def test_duplicates_appear_only_as_links_on_the_original(self) -> None:
        original, copy = self.seed("a"), self.seed("b", source="linkedin")
        self.db.mark_duplicate(copy, original)
        items = self.get("/api/opportunities?filter=all")[1]
        self.assertEqual([item["id"] for item in items], [original])
        self.assertEqual(items[0]["also_on"], [{"source": "linkedin", "raw_url": "https://acme.gupy.io/b"}])

    def test_unknown_filter(self) -> None:
        self.assertEqual(self.get("/api/opportunities?filter=nada")[0], 400)


class TestBadInput(PanelTestCase):
    def test_invalid_ids_and_routes(self) -> None:
        for bad in ("abc", "-1", "+1", "1_0", "1.5", "%31", "9" * 30):
            with self.subTest(id=bad):
                self.assertEqual(self.post(f"/api/opportunities/{bad}/ignore")[0], 400)
        for path in ("/api/opportunities/1/delete", "/api/opportunities/1", "/api/nada", "/"):
            self.assertEqual(self.post(path)[0], 404)
        self.assertEqual(self.get("/api/nada")[0], 404)

    def test_unknown_opportunity(self) -> None:
        for action in ("approve", "ignore", "mark_applied", "reopen", "interview"):
            status, result = self.post(f"/api/opportunities/999/{action}")
            self.assertEqual((status, result["ok"]), (200, False))

    def test_malformed_json(self) -> None:
        opp_id = self.seed("a", "APPLIED")
        for path in ("/api/vault", f"/api/opportunities/{opp_id}/stage"):
            for body in (b"", b"{", b"[]", b"null", b'"x"', b"\xff\xfe", b"[" * 10_000):
                with self.subTest(path=path, body=body[:10]):
                    self.assertEqual(self.raw("POST", path, body)[0], 400)
        self.assertEqual(self.post(f"/api/opportunities/{opp_id}/stage", {"stage": ["enviada"]})[0], 400)
        self.assertEqual(self.post("/api/vault", {"service": 1, "username": {}, "password": []})[0], 400)

    def test_body_size(self) -> None:
        self.assertEqual(self.raw("POST", "/api/vault", headers={"Content-Length": str(MAX_BODY_BYTES + 1)})[0], 413)
        for length in ("-1", "abc", "1_0"):
            self.assertEqual(self.raw("POST", "/api/vault", headers={"Content-Length": length})[0], 400)

    def test_vault_accepts_only_known_services_and_never_returns_secrets(self) -> None:
        login = {"username": "pessoa@example.com", "password": "segredo-123"}
        for service in ("", "outro", "../gupy", "gupy/x"):
            self.assertEqual(self.post("/api/vault", {"service": service, **login})[0], 400)
        self.assertEqual(self.post("/api/vault", {"service": "gupy", "username": "x"})[0], 400)
        self.assertEqual(self.orch.vault.list_services(), [])

        with mock.patch.object(self.orch.vault, "set_credentials") as save:
            for service in ("linkedin", "infojobs", "indeed", "gupy", "vagas"):
                self.assertEqual(self.post("/api/vault", {"service": service, **login})[0], 200)
            self.assertEqual(save.call_count, 5)

        status, body, _ = self.raw("POST", "/api/vault", json.dumps({"service": " Vagas ", **login}))
        self.assertEqual(status, 200)
        self.assertEqual(self.orch.vault.get_credentials("vagas"), login)
        for text in (body, self.raw("GET", "/api/stats")[1]):
            self.assertNotIn(b"segredo-123", text)
            self.assertNotIn(b"pessoa@example.com", text)

    def test_files_outside_outputs_or_of_other_types_are_not_served(self) -> None:
        folder = self.cfg.outputs_dir / "curriculos"
        folder.mkdir(parents=True)
        (folder / "carta.txt").write_text("Olá, seleção", encoding="utf-8")
        (folder / "prefill.json").write_text("{}", encoding="utf-8")
        (folder / "page.html").write_text("<script></script>", encoding="utf-8")

        def fetch(path) -> int:
            return self.raw("GET", "/api/output-file?path=" + urllib.parse.quote(str(path)))[0]

        self.assertEqual(fetch(folder / "carta.txt"), 200)
        blocked = [
            "", "\0", folder, folder / "prefill.json", folder / "page.html", folder / "missing.pdf",
            self.cfg.data_dir / "master_resume.json", folder / ".." / ".." / "data" / "radar.db",
            f"{self.cfg.outputs_dir}x/file.pdf",
        ]
        for path in blocked:
            with self.subTest(path=str(path)):
                self.assertEqual(fetch(path), 404)

    def test_network_paths_are_refused_without_being_opened(self) -> None:
        with mock.patch.object(Path, "resolve", side_effect=AssertionError("touched the path")):
            for path in (r"\\evil.example\share\a.pdf", "//evil.example/share/a.pdf"):
                status = self.raw("GET", "/api/output-file?path=" + urllib.parse.quote(path))[0]
                self.assertEqual(status, 404)


class TestPageSource(unittest.TestCase):
    def test_no_html_injection_points_or_external_requests(self) -> None:
        page = DASHBOARD_HTML.read_text(encoding="utf-8")
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(sink, page)
        self.assertIsNone(re.search(r"<[^>]*\son\w+\s*=", page))
        self.assertIsNone(re.search(r"""(?:src|href)\s*=\s*["'](?:https?:)?//|@import|url\(""", page))
        for link in re.findall(r"<a [^>]*_blank[^>]*>", page):
            self.assertIn("noopener", link)


if __name__ == "__main__":
    unittest.main()
