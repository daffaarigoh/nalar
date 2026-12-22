"""Server-attested identities; document contents and browser fields never choose owners."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import time


@dataclass(frozen=True)
class Principal:
    owner_id: str
    role: str

    @property
    def scope(self) -> str | None:
        return None if self.role == "admin" else self.owner_id


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def issue_assertion(subject: str, role: str, secret: str, *, now: int | None = None) -> str:
    """For a trusted server integration only; never expose the key to a browser."""
    if len(secret) < 32 or role not in {"user", "admin"} or not subject or len(subject) > 200:
        raise ValueError("Invalid server identity configuration")
    stamp = int(time.time()) if now is None else now
    payload = _encode(json.dumps({"sub": subject, "role": role, "aud": "rehat", "iat": stamp,
                                  "exp": stamp + 300}, sort_keys=True, separators=(",", ":")).encode())
    signature = _encode(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return payload + "." + signature


class IdentityVerifier:
    def __init__(self, settings):
        self.mode = settings.identity_mode
        self.secret = settings.identity_secret
        if self.mode not in {"single_operator", "signed_proxy"}:
            raise ValueError("Mode identitas server tidak didukung.")
        if self.mode == "signed_proxy" and (len(self.secret) < 32 or not settings.require_token):
            raise ValueError("Mode banyak pengguna memerlukan secret identitas minimal 32 karakter dan token transport server.")

    def resolve(self, assertion: str | None, *, now: int | None = None) -> Principal:
        if self.mode == "single_operator":
            return Principal("local-operator", "admin")
        if not assertion or len(assertion) > 4096:
            raise ValueError("Identitas server diperlukan.")
        try:
            payload, signature = assertion.split(".")
            expected = _encode(hmac.new(self.secret.encode(), payload.encode(), hashlib.sha256).digest())
            if not hmac.compare_digest(signature, expected):
                raise ValueError("Invalid signature")
            claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            subject, role, issued, expires = claims["sub"], claims["role"], claims["iat"], claims["exp"]
            stamp = int(time.time()) if now is None else now
            if (claims.get("aud") != "rehat" or not isinstance(subject, str) or not 1 <= len(subject) <= 200
                    or role not in {"user", "admin"} or type(issued) is not int or type(expires) is not int
                    or issued > stamp + 30 or issued < stamp - 300 or expires <= stamp
                    or not issued < expires <= issued + 300):
                raise ValueError("Invalid claims")
            return Principal(hashlib.sha256(subject.encode()).hexdigest(), role)
        except Exception:
            raise ValueError("Identitas server tidak valid atau kedaluwarsa.") from None
