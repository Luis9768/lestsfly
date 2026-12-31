"""Lightweight local HTTP server for the Radar 1-Click Dashboard.

Approving a job submits a real application, so every request must prove it comes from the panel itself:
the Host must be the local address (DNS rebinding) and a POST must not originate from another site.
"""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import os
import re
import sys
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from app.documents.renderer import candidate_file_prefix, load_resume
from app.orchestrator import RadarOrchestrator

DASHBOARD_HTML = Path(__file__).resolve().parent / "dashboard.html"

MAX_BODY_BYTES = 16 * 1024
_NO_LIMIT = 1_000_000

VAULT_SERVICES = ("linkedin", "infojobs", "indeed", "gupy", "vagas")

_FILE_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".ics": "text/calendar; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}

_ALWAYS_HIDDEN = {"DUPLICATE"}
_STATUS_FILTERS: dict[str, set[str]] = {
    "pending": {"NEW", "NOTIFIED"},
    "attention": {"WAITING_USER", "SUBMIT_UNCONFIRMED", "PAUSED_NEEDS_USER"},
    "processed": {
        "APPROVED", "QUEUED", "APPLYING", "WAITING_USER", "SUBMIT_UNCONFIRMED",
        "PAUSED_NEEDS_USER", "APPLIED", "SAVED_RADAR",
    },
    "applications": {"APPLIED"},
    "filtered": {"FILTERED"},
}
# filter -> (hidden statuses, extra list_opportunities arguments)
_EXCLUDING_FILTERS: dict[str, tuple[set[str], dict[str, Any]]] = {
    "banks": ({"FILTERED", "IGNORED"}, {"only_banks": True}),
    "concursos": ({"FILTERED", "IGNORED"}, {"kind": "concurso"}),
    "all": ({"FILTERED"}, {}),
}


class _BadRequest(Exception):
    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST) -> None:
        super().__init__(message)
        self.status = status


def _list_for_filter(orchestrator: RadarOrchestrator, name: str) -> list[dict[str, Any]]:
    """Filter by status inside the query, so hidden rows never use up the limit."""
    db = orchestrator.db
    if name in _STATUS_FILTERS:
        statuses, extra_args = _STATUS_FILTERS[name], {}
    elif name in _EXCLUDING_FILTERS:
        hidden, extra_args = _EXCLUDING_FILTERS[name]
        statuses = set(db.get_stats()["by_status"]) - hidden
    else:
        raise _BadRequest("Filtro desconhecido.")

    # Keyed by id: a job may change status between two of these queries.
    found: dict[int, dict[str, Any]] = {}
    for status in statuses - _ALWAYS_HIDDEN:
        for item in db.list_opportunities(status=status, limit=_NO_LIMIT, **extra_args):
            item.pop("description", None)  # long, and the panel does not show it
            found[item["id"]] = item
    return sorted(found.values(), key=lambda o: (o["is_bank"], o["match_score"], o["id"]), reverse=True)


def _page_with_policy() -> tuple[bytes, str]:
    """The page plus a policy that only lets its own script run (second barrier against injected HTML)."""
    page = DASHBOARD_HTML.read_text(encoding="utf-8")  # also normalizes line endings, as the browser does
    hashes = " ".join(
        f"'sha256-{base64.b64encode(hashlib.sha256(code.encode('utf-8')).digest()).decode('ascii')}'"
        for code in re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
    )
    policy = (
        f"default-src 'none'; script-src {hashes}; style-src 'unsafe-inline'; img-src data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return page.encode("utf-8"), policy


class _PanelServer(ThreadingHTTPServer):
    """On Windows, address reuse would let two copies of the system share the port and the database."""

    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def create_server(orchestrator: RadarOrchestrator, host: str, port: int) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer bound to the given orchestrator."""

    # The panel has no password, so it must never be reachable from the network.
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("WEB_HOST precisa ser 127.0.0.1 ou localhost.")
    local_names = {"127.0.0.1", "localhost", "[::1]"}
    if host not in ("", "0.0.0.0", "::"):
        local_names.add(f"[{host.lower()}]" if ":" in host else host.lower())

    class RadarHandler(BaseHTTPRequestHandler):
        timeout = 20  # a client that stops sending must not hold a thread forever

        def log_message(self, format: str, *args: Any) -> None:
            return

        # ---- responses ----------------------------------------------------------------

        def _send(self, raw: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK, **headers: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(raw)

        def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(raw, "application/json; charset=utf-8", status)

        def _send_error(self, message: str, status: HTTPStatus) -> None:
            self._send_json({"ok": False, "message": message}, status)

        def _send_file(self, raw_path: str) -> None:
            # Compare the text of the path first: merely resolving \\server\share would contact that server.
            root = os.path.abspath(orchestrator.cfg.outputs_dir)
            wanted = Path(os.path.abspath(raw_path)) if raw_path and "\0" not in raw_path else None
            if wanted and wanted.is_relative_to(root) and wanted.suffix.lower() in _FILE_TYPES:
                resolved = wanted.resolve()
                if resolved.is_relative_to(Path(root).resolve()) and resolved.is_file():
                    self._send(resolved.read_bytes(), _FILE_TYPES[wanted.suffix.lower()])
                    return
            self._send_error("Arquivo não encontrado.", HTTPStatus.NOT_FOUND)

        # ---- request checks -----------------------------------------------------------

        def _host_is_local(self) -> bool:
            port_now = self.server.server_address[1]
            hosts = self.headers.get_all("Host") or []
            return len(hosts) == 1 and hosts[0].lower() in {f"{name}:{port_now}" for name in local_names}

        def _comes_from_panel(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is not None and origin.lower() != f"http://{self.headers['Host'].lower()}":
                return False
            return self.headers.get("Sec-Fetch-Site", "none").lower() in ("same-origin", "none")

        def _read_body(self) -> bytes:
            declared = self.headers.get("Content-Length", "0").strip()
            if not re.fullmatch(r"[0-9]{1,12}", declared):
                raise _BadRequest("Tamanho da requisição inválido.")
            length = int(declared)
            if length > MAX_BODY_BYTES:
                raise _BadRequest("Requisição grande demais.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return self.rfile.read(length)

        @staticmethod
        def _parse_strings(body: bytes, *names: str) -> list[str]:
            """Read the named text fields from a JSON object; absent ones become empty."""
            try:
                payload = json.loads(body.decode("utf-8"))
            except (ValueError, RecursionError):
                raise _BadRequest("JSON inválido.") from None
            if not isinstance(payload, dict):
                raise _BadRequest("JSON inválido.")
            values = [payload.get(name, "") for name in names]
            if not all(isinstance(value, str) for value in values):
                raise _BadRequest("Os campos precisam ser texto.")
            return values

        def _handle(self, route: Any) -> None:
            try:
                if not self._host_is_local():
                    raise _BadRequest("Endereço não permitido.", HTTPStatus.FORBIDDEN)
                try:
                    parsed = urllib.parse.urlparse(self.path)
                except ValueError:
                    raise _BadRequest("Endereço inválido.") from None
                route(parsed)
            except _BadRequest as exc:
                self._send_error(str(exc), exc.status)
            except (ConnectionError, TimeoutError):
                self.close_connection = True
            except Exception as exc:
                # Only the type: the message could carry form data.
                print(f"[Painel] {self.command} falhou: {type(exc).__name__}", file=sys.stderr, flush=True)
                self._send_error(
                    f"Erro interno ({type(exc).__name__}). Tente de novo.", HTTPStatus.INTERNAL_SERVER_ERROR
                )

        def do_GET(self) -> None:
            self._handle(self._get)

        def do_POST(self) -> None:
            self._handle(self._post)

        # ---- routes -------------------------------------------------------------------

        def _get(self, parsed: urllib.parse.ParseResult) -> None:
            query = urllib.parse.parse_qs(parsed.query)

            if parsed.path == "/":
                page, policy = _page_with_policy()
                self._send(page, "text/html; charset=utf-8", Content_Security_Policy=policy)
            elif parsed.path == "/api/stats":
                stats = orchestrator.db.get_stats()
                stats["vault_services"] = orchestrator.vault.list_services()
                stats["apply_mode"] = orchestrator.cfg.apply_mode
                stats["port"] = orchestrator.cfg.web_port
                self._send_json(stats)
            elif parsed.path == "/api/opportunities":
                self._send_json(_list_for_filter(orchestrator, (query.get("filter") or ["pending"])[0]))
            elif parsed.path == "/api/base-file":
                is_ats = (query.get("kind") or ["ats"])[0] == "ats"
                prefix = candidate_file_prefix(load_resume(orchestrator.cfg.master_resume_path))
                name = f"{prefix}_Curriculo_Base_{'ATS' if is_ats else 'Descritivo'}.pdf"
                self._send_file(str(orchestrator.cfg.outputs_dir / "base" / name))
            elif parsed.path == "/api/output-file":
                self._send_file((query.get("path") or [""])[0])
            else:
                self._send_error("Não encontrado.", HTTPStatus.NOT_FOUND)

        def _post(self, parsed: urllib.parse.ParseResult) -> None:
            # Read first: on Windows, answering with unread data can reset the connection.
            body = self._read_body()
            if not self._comes_from_panel():
                raise _BadRequest("Só o próprio painel pode fazer isso.", HTTPStatus.FORBIDDEN)

            if parsed.path == "/api/collect":
                self._send_json(orchestrator.run_discovery_cycle())
                return
            if parsed.path == "/api/refilter":
                self._send_json(orchestrator.refilter_pending())
                return
            if parsed.path == "/api/vault":
                self._save_login(body)
                return

            actions = {
                "approve": orchestrator.approve_opportunity,
                "ignore": orchestrator.ignore_opportunity,
                "continue": orchestrator.continue_application,
                "cancel": orchestrator.cancel_application,
                "mark_applied": orchestrator.mark_applied,
                "reopen": orchestrator.reopen,
                "interview": orchestrator.prepare_interview,
                "stage": orchestrator.set_stage,
            }
            match = re.fullmatch(r"/api/opportunities/([^/]+)/([a-z_]+)", parsed.path)
            if not match or match[2] not in actions:
                self._send_error("Não encontrado.", HTTPStatus.NOT_FOUND)
                return
            if not re.fullmatch(r"[0-9]{1,18}", match[1]):
                raise _BadRequest("Número da vaga inválido.")
            extra_args = self._parse_strings(body, "stage") if match[2] == "stage" else []
            self._send_json(actions[match[2]](int(match[1]), *extra_args))

        def _save_login(self, body: bytes) -> None:
            service, username, password = self._parse_strings(body, "service", "username", "password")
            service, username = service.strip().lower(), username.strip()
            if service not in VAULT_SERVICES:
                raise _BadRequest("Plataforma desconhecida.")
            if not (username and password):
                raise _BadRequest("Preencha plataforma, login e senha.")
            orchestrator.vault.set_credentials(service, username, password)
            self._send_json({
                "ok": True,
                "message": f"Login de {service} salvo com criptografia DPAPI.",
                "services": orchestrator.vault.list_services(),
            })

    return _PanelServer((host, port), RadarHandler)
