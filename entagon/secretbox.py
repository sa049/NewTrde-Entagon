"""Fernet box for platform and AI secrets.

The key is never something the operator has to make: `ENTAGON_ENCRYPTION_KEY` wins when it
is set, otherwise the server creates one on first use and keeps it in the key file
(`ENTAGON_KEY_FILE`, default `.entagon/encryption.key`, mode 0600).
"""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from entagon.config import get_settings
from entagon.errors import AppError


def key_file() -> Path:
    return Path(get_settings().key_file).expanduser()


def generate_key() -> str:
    return Fernet.generate_key().decode("utf-8")


def _create_key_file(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    key = generate_key()
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:  # another process won the race: use its key
        return path.read_text(encoding="utf-8").strip()
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(key + "\n")
    return key


def resolve_key() -> str:
    configured = get_settings().encryption_key
    if configured:
        return configured
    path = key_file()
    try:
        stored = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return _create_key_file(path)
    if stored:
        return stored
    path.unlink(missing_ok=True)  # an empty leftover file must not become a broken key
    return _create_key_file(path)


def key_available() -> bool:
    return bool(get_settings().encryption_key) or key_file().exists()


def _fernet() -> Fernet:
    try:
        return Fernet(resolve_key().encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise AppError(
            "encryption_key_invalid",
            "The Fernet key (ENTAGON_ENCRYPTION_KEY or the key file) is not valid.",
            status_code=503,
        ) from exc


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise AppError(
            "secret_decrypt_failed",
            "Stored secret cannot be decrypted with the current key "
            "(ENTAGON_ENCRYPTION_KEY or the key file changed).",
            status_code=500,
        ) from exc
