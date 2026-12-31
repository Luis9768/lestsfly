"""Application configuration loader (.env + data/targets.json)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT_DIR / "data"
OUTPUTS_DIR = ROOT_DIR / "outputs"


def _load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class AppConfig:
    root_dir: Path
    data_dir: Path
    outputs_dir: Path
    db_path: Path
    master_resume_path: Path
    targets_path: Path
    targets: dict[str, Any]
    scan_interval_hours: int
    apply_mode: str
    human_wait_minutes: int
    notify_mode: str
    digest_hour: int
    web_host: str
    web_port: int
    telegram_bot_token: str
    telegram_chat_id: str
    gemini_api_key: str
    openai_api_key: str
    openai_base_url: str
    llm_model: str


def load_config(root_dir: Path | None = None) -> AppConfig:
    """Load configuration from environment variables and targets.json."""
    base = root_dir or ROOT_DIR
    _load_dotenv(base / ".env")
    data_dir = base / "data"
    targets_path = data_dir / "targets.json"
    targets: dict[str, Any] = {}
    if targets_path.exists():
        targets = json.loads(targets_path.read_text(encoding="utf-8-sig"))

    default_interval = int(targets.get("schedule", {}).get("interval_hours", 1))
    interval = int(os.getenv("SCAN_INTERVAL_HOURS", str(default_interval)))

    return AppConfig(
        root_dir=base,
        data_dir=data_dir,
        outputs_dir=base / "outputs",
        db_path=data_dir / "radar.db",
        master_resume_path=data_dir / "master_resume.json",
        targets_path=targets_path,
        targets=targets,
        scan_interval_hours=max(1, interval),
        apply_mode=os.getenv("APPLY_MODE", "assisted"),
        human_wait_minutes=max(1, int(os.getenv("HUMAN_WAIT_MINUTES", "30"))),
        notify_mode=os.getenv("NOTIFY_MODE", "digest").strip().lower(),
        digest_hour=min(23, max(0, int(os.getenv("DIGEST_HOUR", "18")))),
        web_host=os.getenv("WEB_HOST", "127.0.0.1"),
        web_port=int(os.getenv("WEB_PORT", "3000")),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip(),
        llm_model=os.getenv("LLM_MODEL", "gemini-2.5-flash").strip(),
    )
