"""Local Windows DPAPI encrypted credential vault (no plaintext passwords on disk)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import re
from pathlib import Path


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(raw: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI vault requires Windows.")
    blob_in = _DataBlob(len(raw), ctypes.create_string_buffer(raw, len(raw)))
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "AdaptadorCurriculosVault",
        None,
        None,
        None,
        0,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(encrypted: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI vault requires Windows.")
    blob_in = _DataBlob(len(encrypted), ctypes.create_string_buffer(encrypted, len(encrypted)))
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        0,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


class LocalVault:
    """Stores platform login credentials encrypted under the current Windows user profile."""

    def __init__(self, vault_dir: Path) -> None:
        self.vault_dir = vault_dir
        self.vault_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _safe_name(service: str) -> str:
        return re.sub(r"[^a-zA-Z0-9_-]", "_", service.lower())

    def set_credentials(self, service: str, username: str, password: str) -> Path:
        payload = json.dumps({"username": username, "password": password}).encode("utf-8")
        encrypted = _dpapi_protect(payload)
        target = self.vault_dir / f"{self._safe_name(service)}.dpapi"
        target.write_bytes(encrypted)
        return target

    def get_credentials(self, service: str) -> dict[str, str] | None:
        target = self.vault_dir / f"{self._safe_name(service)}.dpapi"
        if not target.exists():
            return None
        decrypted = _dpapi_unprotect(target.read_bytes())
        return json.loads(decrypted.decode("utf-8"))

    def has_credentials(self, service: str) -> bool:
        return (self.vault_dir / f"{self._safe_name(service)}.dpapi").exists()

    def list_services(self) -> list[str]:
        return sorted(p.stem for p in self.vault_dir.glob("*.dpapi"))

    def delete_credentials(self, service: str) -> bool:
        target = self.vault_dir / f"{self._safe_name(service)}.dpapi"
        if target.exists():
            target.unlink()
            return True
        return False
