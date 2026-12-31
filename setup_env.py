"""Configura o arquivo .env perguntando uma coisa de cada vez. Nada secreto aparece na tela."""

from __future__ import annotations

import getpass
import re
import secrets
import time
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parent
_TOKEN = re.compile(r"\d+:[A-Za-z0-9_-]{20,}")
_FIND_ATTEMPTS = 5


def _key_of(line: str) -> str:
    """The key a .env line sets, read the same way app/config.py reads it."""
    line = line.strip()
    return "" if line.startswith("#") or "=" not in line else line.partition("=")[0].strip()


def read_values(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8-sig").splitlines():
            key = _key_of(line)
            if key:
                # app/config.py keeps the first occurrence of a repeated key.
                values.setdefault(key, line.partition("=")[2].strip().strip('"').strip("'"))
    return values


def save_values(env_path: Path, new_values: dict[str, str]) -> None:
    """Replace only the given keys, keeping every other line as it is."""
    template = env_path if env_path.exists() else env_path.with_name(".env.example")
    lines = template.read_text(encoding="utf-8-sig").splitlines() if template.exists() else []
    pending = dict(new_values)
    for i, line in enumerate(lines):
        key = _key_of(line)
        if key in pending:
            lines[i] = f"{key}={pending.pop(key)}"
    lines += [f"{key}={value}" for key, value in pending.items()]
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def ask_secret(label: str, current: str) -> str:
    """Return the typed value, or "" when the user pressed Enter."""
    hint = "Enter mantém o atual" if current else "Enter pula"
    while True:
        value = getpass.getpass(f"{label} ({hint}; o texto não aparece ao colar): ").strip()
        if value.isascii() and value.isprintable() and not re.search(r"[\s\"']", value):
            return value
        print("Veio um caractere estranho. No terminal, cole com o botão direito do mouse.")


def telegram(token: str, method: str, **payload: Any) -> tuple[Any, str]:
    """Return (result, error message). Errors never include the URL, which carries the token."""
    try:
        resp = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=15)
        body = resp.json()
    except Exception as exc:
        return None, f"Não consegui falar com o Telegram ({type(exc).__name__})."
    if resp.ok and body.get("ok"):
        return body.get("result"), ""
    if resp.status_code in (401, 404):
        return None, "O Telegram não aceitou esse token."
    if resp.status_code == 409:
        return None, "Outro programa está usando o bot. Feche o run_system.py e tente de novo."
    return None, f"O Telegram respondeu com erro {resp.status_code}."


def ask_token(current: str) -> tuple[str, bool]:
    """Return (working token or "", whether it is new)."""
    print("\n1) Telegram\nNo Telegram, fale com o @BotFather, mande /newbot e copie o token que ele der.")
    while True:
        typed = ask_secret("Token do bot", current)
        token = typed or current
        if not token:
            print("Telegram pulado.")
            return "", False
        if _TOKEN.fullmatch(token):
            bot, error = telegram(token, "getMe")
        else:
            bot, error = None, "Isso não parece um token do BotFather."
        if bot:
            print(f"Token certo! Seu bot é @{bot.get('username', '?')}.")
            return token, bool(typed)
        print(error)
        if not typed:
            print("Mantive o token atual, sem conseguir testar.")
            return "", False


def find_chat(updates: list[dict[str, Any]], code: str) -> dict[str, Any] | None:
    """The private chat that sent the code. A group would let other people approve applications."""
    for update in reversed(updates):
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        if chat.get("type") == "private" and code in str(message.get("text") or ""):
            return chat
    return None


def ask_chat(token: str, current: str) -> str:
    """Return the confirmed chat id, or "" when skipped."""
    if current and input("Já existe uma conversa configurada. Trocar? (s/N): ").strip().lower() != "s":
        return ""
    # The radar asks only for button clicks and Telegram remembers that choice, so ask for messages first.
    # No offset is sent, so approval clicks still waiting for the radar are not discarded.
    _, error = telegram(token, "getUpdates", allowed_updates=["message"])
    if error:
        print(error)
    code = f"radar-{secrets.randbelow(900000) + 100000}"
    print(f"Agora abra a conversa com o seu bot, toque em Iniciar e mande esta mensagem: {code}")
    while True:
        if input("Mandou? Aperte Enter (ou digite p para pular): ").strip().lower() == "p":
            return ""
        chat = None
        for attempt in range(_FIND_ATTEMPTS):
            updates, error = telegram(token, "getUpdates", allowed_updates=["message"])
            chat = find_chat(updates or [], code)
            if chat or error:
                break
            if attempt < _FIND_ATTEMPTS - 1:
                time.sleep(2)
        if not chat:
            print(error or "Ainda não achei a mensagem. Confira se mandou o código para o bot certo.")
            continue
        name = " ".join(str(chat[k]) for k in ("first_name", "last_name") if chat.get(k)) or "sem nome"
        if input(f"Achei a conversa de {name}. É você? (s/n): ").strip().lower() == "s":
            return str(chat["id"])
        print("Certo, não salvei essa conversa.")


def run(env_path: Path) -> None:
    current = read_values(env_path)

    def save(key: str, value: str) -> None:
        save_values(env_path, {key: value})
        current[key] = value
        print("Salvo.")

    token, is_new = ask_token(current.get("TELEGRAM_BOT_TOKEN", ""))
    if is_new:
        save("TELEGRAM_BOT_TOKEN", token)
    if token:
        chat_id = ask_chat(token, current.get("TELEGRAM_CHAT_ID", ""))
        if chat_id:
            save("TELEGRAM_CHAT_ID", chat_id)

    print(
        "\n2) Inteligência artificial (opcional)\n"
        "Melhora o resumo das vagas e do currículo. Com uma chave, o texto das vagas e parte do seu\n"
        "currículo são enviados para o serviço. Uma chave basta; se houver as duas, a do Gemini é usada."
    )
    for key, label in (("GEMINI_API_KEY", "Chave do Gemini"), ("OPENAI_API_KEY", "Chave da OpenAI")):
        value = ask_secret(label, current.get(key, ""))
        if value:
            save(key, value)

    print("\nPronto. Se o run_system.py estiver aberto, feche e abra de novo para valer.")


def main() -> None:
    try:
        run(ROOT / ".env")
    except (KeyboardInterrupt, EOFError):
        print("\nParei aqui. O que já apareceu como “Salvo” continua salvo.")
    except UnicodeDecodeError:
        print("O arquivo .env não está em UTF-8. Salve-o como UTF-8 no Bloco de Notas e rode de novo.")


if __name__ == "__main__":
    main()
