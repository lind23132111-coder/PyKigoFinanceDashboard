"""macOS Keychain secret access (via Python keyring) and in-memory PDF decryption."""

from __future__ import annotations

import io
import os
import keyring
from keyring.errors import KeyringLocked, KeyringError
from pypdf import PdfReader
import pdfplumber

KEYCHAIN_SERVICE = "com.kigochen.finance-ingest"


class KeychainLockedError(RuntimeError):
    """Raised when macOS Keychain is locked (e.g., screen locked during launchd)."""


class KeychainNotFoundError(KeyError):
    """Raised when an expected secret key is not configured in Keychain."""


class InvalidPdfPasswordError(ValueError):
    """Raised when an encrypted PDF cannot be opened with the provided password."""


def get_secret(account_key: str, *, env_fallback: str | None = None) -> str:
    """Retrieve a secret from macOS Keychain via Security.framework (never argv)."""
    try:
        value = keyring.get_password(KEYCHAIN_SERVICE, account_key)
    except KeyringLocked as exc:
        raise KeychainLockedError(f"Keychain is locked while reading {account_key}") from exc
    except KeyringError as exc:
        msg = str(exc).lower()
        if "-25308" in msg or "interaction" in msg or "locked" in msg:
            raise KeychainLockedError(f"Keychain interaction not allowed for {account_key}") from exc
        raise

    if value:
        return value
    if env_fallback and os.environ.get(env_fallback):
        return os.environ[env_fallback]
    raise KeychainNotFoundError(f"Secret '{account_key}' not found in Keychain service '{KEYCHAIN_SERVICE}'")


def set_secret(account_key: str, secret_value: str) -> None:
    """Store a secret in macOS Keychain without touching shell argv or disk."""
    keyring.set_password(KEYCHAIN_SERVICE, account_key, secret_value)


def extract_pdf_text_in_memory(pdf_bytes: bytes, password: str | None = None) -> str:
    """Decrypt PDF strictly in memory (io.BytesIO) and extract plain text across all pages."""
    buf = io.BytesIO(pdf_bytes)
    reader = PdfReader(buf)
    if reader.is_encrypted:
        if not password:
            raise InvalidPdfPasswordError("PDF is encrypted but no password was provided")
        status = reader.decrypt(password)
        if status == 0:
            raise InvalidPdfPasswordError("Failed to decrypt PDF with configured password")

    # Use pdfplumber for layout-preserving text extraction in memory
    pages_text: list[str] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes), password=password or "") as pdf:
        for page in pdf.pages:
            txt = page.extract_text(layout=True) or page.extract_text() or ""
            if txt.strip():
                pages_text.append(txt)

    if pages_text:
        return "\n".join(pages_text)

    # Fallback to pypdf text extraction if pdfplumber yields empty
    return "\n".join((p.extract_text() or "") for p in reader.pages)
