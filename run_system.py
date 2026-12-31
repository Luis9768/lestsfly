"""Entrypoint to run the Radar IT Job/Concurso & Resume Adapter system."""

from __future__ import annotations

import argparse
import getpass
import json
import threading
import time

from app.config import load_config
from app.orchestrator import RadarOrchestrator
from app.web.server import create_server


def _scheduler_loop(orchestrator: RadarOrchestrator, stop_event: threading.Event) -> None:
    interval_seconds = max(3600, orchestrator.cfg.scan_interval_hours * 3600)
    # If DB already has opportunities from a recent run, wait one interval before next background scan
    if orchestrator.db.get_stats().get("total", 0) > 0:
        stop_event.wait(interval_seconds)
    while not stop_event.is_set():
        try:
            summary = orchestrator.run_discovery_cycle()
        except Exception as exc:
            print(f"[Coleta] falhou: {type(exc).__name__}. Tento de novo no próximo ciclo.", flush=True)
            stop_event.wait(interval_seconds)
            continue
        print(
            f"[Coleta] total={summary['collected_count']} "
            f"relevantes={summary['relevant_count']} novas={summary['new_count']} "
            f"erros={len(summary['errors'])}",
            flush=True,
        )
        stop_event.wait(interval_seconds)


def _telegram_loop(orchestrator: RadarOrchestrator, stop_event: threading.Event) -> None:
    if not orchestrator.notifier.enabled:
        return
    while not stop_event.is_set():
        try:
            orchestrator.poll_telegram_once()
        except Exception as exc:
            print(f"[Telegram] falhou: {type(exc).__name__}", flush=True)
        time.sleep(2)


def _digest_loop(orchestrator: RadarOrchestrator, stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            orchestrator.send_digest_if_due()
        except Exception as exc:
            print(f"[Resumo diário] falhou: {type(exc).__name__}", flush=True)
        stop_event.wait(60)


def main() -> None:
    parser = argparse.ArgumentParser(description="Radar & Adaptador de Currículos TI")
    parser.add_argument("--once", action="store_true", help="Executa um ciclo completo de coleta e sai.")
    parser.add_argument("--set-login", metavar="PLATAFORMA", help="Salva login/senha no cofre DPAPI do Windows.")
    parser.add_argument(
        "--refilter", action="store_true", help="Reavalia as vagas pendentes com o filtro atual e sai."
    )
    args = parser.parse_args()

    cfg = load_config()
    orchestrator = RadarOrchestrator(cfg)

    if args.set_login:
        user = input(f"Usuário/E-mail para {args.set_login}: ").strip()
        pwd = getpass.getpass(f"Senha para {args.set_login}: ")
        path = orchestrator.vault.set_credentials(args.set_login, user, pwd)
        print(f"Credenciais protegidas via DPAPI salvas em: {path}")
        return

    if args.refilter:
        print(json.dumps(orchestrator.refilter_pending(), ensure_ascii=False, indent=2))
        return

    if args.once:
        summary = orchestrator.run_discovery_cycle()
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return

    # Taking the port first guarantees a single running copy before touching pending applications.
    try:
        server = create_server(orchestrator, cfg.web_host, cfg.web_port)
    except OSError:
        print(f"A porta {cfg.web_port} já está em uso: feche o painel que está aberto (Ctrl+C) e tente de novo.")
        return
    orchestrator.worker.recover_interrupted()
    stop_event = threading.Event()
    sched_thread = threading.Thread(
        target=_scheduler_loop, args=(orchestrator, stop_event), daemon=True
    )
    tg_thread = threading.Thread(
        target=_telegram_loop, args=(orchestrator, stop_event), daemon=True
    )
    threading.Thread(target=_digest_loop, args=(orchestrator, stop_event), daemon=True).start()
    sched_thread.start()
    tg_thread.start()

    print(f"Painel Web ativo em http://{cfg.web_host}:{cfg.web_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stop_event.set()
        server.shutdown()


if __name__ == "__main__":
    main()
