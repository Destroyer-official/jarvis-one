"""Zero-token credential broker (L7-04).

Prevents raw API keys, tokens, or passwords from entering LLM prompts,
``WarmPythonWorker``/``WarmShellWorker`` environment variables, logs, or traces:
- Stores secrets out-of-band keyed by opaque reference IDs.
- Exposes only opaque placeholder tokens (``{{SECRET:<ref>}}``) to models/workers.
- Swaps real secret values *only* at the authorized outbound boundary after
  verifying destination host, caller scope, expiry, and revocation status.
- Redacts raw secret values and their base64 encodings from text/traces/errors.
"""

from __future__ import annotations

import base64
import fnmatch
import re
import threading
import time
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional
from urllib.parse import quote, urlparse

_PLACEHOLDER_RE = re.compile(r"\{\{SECRET:([A-Za-z0-9._\-]{2,64})\}\}")

_SENSITIVE_ENV_RE = re.compile(
    r"(?:API_?KEY|SECRET|TOKEN|PASSWORD|PASSWD|AUTH(?:ORIZATION)?|PRIVATE_?KEY|COOKIE|CREDENTIAL|BEARER)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SecretPolicy:
    ref: str
    allowed_hosts: tuple[str, ...]
    allowed_scopes: tuple[str, ...]
    expires_at: Optional[float] = None
    revoked: bool = False


class CredentialBrokerError(PermissionError):
    """Raised when an unauthorized, expired, or revoked secret swap is attempted."""


class CredentialBroker:
    """In-memory boundary secret broker with host/scope/expiry/revocation enforcement."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._values: dict[str, str] = {}
        self._policies: dict[str, SecretPolicy] = {}

    def register(
        self,
        ref: str,
        value: str,
        *,
        allowed_hosts: Iterable[str],
        allowed_scopes: Iterable[str],
        expires_at: Optional[float] = None,
    ) -> str:
        clean_ref = str(ref or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._\-]{2,64}", clean_ref):
            raise ValueError(f"invalid secret ref: {clean_ref!r}")
        if not value:
            raise ValueError("secret value must not be empty")
        hosts = tuple(
            (h.strip()[1:-1] if (h.strip().startswith("[") and h.strip().endswith("]") and ":" in h) else h.strip()).casefold()
            for h in allowed_hosts
            if h and h.strip()
        )
        scopes = tuple(s.strip().casefold() for s in allowed_scopes if s and s.strip())
        if not hosts:
            raise ValueError("allowed_hosts must not be empty")
        if not scopes:
            raise ValueError("allowed_scopes must not be empty")
        with self._lock:
            self._values[clean_ref] = str(value)
            self._policies[clean_ref] = SecretPolicy(
                ref=clean_ref,
                allowed_hosts=hosts,
                allowed_scopes=scopes,
                expires_at=expires_at,
                revoked=False,
            )
        return self.placeholder(clean_ref)

    @staticmethod
    def placeholder(ref: str) -> str:
        return f"{{{{SECRET:{ref}}}}}"

    def revoke(self, ref: str) -> bool:
        with self._lock:
            pol = self._policies.get(ref)
            if pol is None:
                return False
            self._policies[ref] = SecretPolicy(
                ref=pol.ref,
                allowed_hosts=pol.allowed_hosts,
                allowed_scopes=pol.allowed_scopes,
                expires_at=pol.expires_at,
                revoked=True,
            )
            self._values.pop(ref, None)
            return True

    def list_refs(self) -> list[dict[str, object]]:
        """Metadata-only view (never returns secret values)."""
        with self._lock:
            return [
                {
                    "ref": p.ref,
                    "placeholder": self.placeholder(p.ref),
                    "allowed_hosts": list(p.allowed_hosts),
                    "allowed_scopes": list(p.allowed_scopes),
                    "expires_at": p.expires_at,
                    "revoked": p.revoked,
                }
                for p in self._policies.values()
            ]

    @staticmethod
    def _extract_host(destination: str) -> str:
        raw = str(destination or "").strip()
        if "://" in raw:
            return (urlparse(raw).hostname or "").casefold()
        if raw.startswith("["):
            end = raw.find("]")
            if end != -1:
                return raw[1:end].casefold()
        return raw.split("/", 1)[0].split(":", 1)[0].casefold()

    def _host_allowed(self, host: str, patterns: tuple[str, ...]) -> bool:
        if not host:
            return False
        return any(host == pat or fnmatch.fnmatchcase(host, pat) for pat in patterns)

    def resolve_for_outbound(
        self,
        text: str,
        *,
        destination: str,
        caller_scopes: Iterable[str],
        now: Optional[float] = None,
    ) -> str:
        """Swap opaque ``{{SECRET:ref}}`` placeholders ONLY at an authorized outbound boundary."""
        ts = time.time() if now is None else float(now)
        host = self._extract_host(destination)
        scopes = {s.strip().casefold() for s in caller_scopes if s}

        def _replace(match: re.Match[str]) -> str:
            ref = match.group(1)
            with self._lock:
                pol = self._policies.get(ref)
                val = self._values.get(ref)
            if pol is None:
                raise CredentialBrokerError(f"unknown_secret_ref:{ref}")
            if pol.revoked or val is None:
                raise CredentialBrokerError(f"secret_revoked:{ref}")
            if pol.expires_at is not None and ts >= pol.expires_at:
                raise CredentialBrokerError(f"secret_expired:{ref}")
            if not self._host_allowed(host, pol.allowed_hosts):
                raise CredentialBrokerError(f"destination_not_allowed:{ref}:{host}")
            if not (scopes & set(pol.allowed_scopes)):
                raise CredentialBrokerError(f"scope_not_allowed:{ref}")
            return val

        return _PLACEHOLDER_RE.sub(_replace, str(text or ""))

    def redact_text(self, text: str) -> str:
        """Scrub all active secret values and their base64 encodings from logs/traces."""
        out = str(text or "")
        with self._lock:
            secrets = list(self._values.items())
        for ref, val in secrets:
            if not val:
                continue
            out = out.replace(val, f"[REDACTED:{ref}]")
            if len(val) >= 6:
                b64 = base64.b64encode(val.encode("utf-8")).decode("ascii")
                if len(b64) >= 6:
                    out = out.replace(b64, f"[REDACTED_B64:{ref}]")
                url_enc = quote(val, safe="")
                if url_enc != val:
                    out = out.replace(url_enc, f"[REDACTED_URL:{ref}]")
        return out


def minimal_worker_env(
    base_env: Mapping[str, str],
    *,
    extra_allow: Iterable[str] = (),
) -> dict[str, str]:
    """Strip sensitive credential env vars before spawning untrusted/general workers."""
    allow = {k.casefold() for k in extra_allow}
    out: dict[str, str] = {}
    for key, val in base_env.items():
        if key.casefold() in allow:
            out[key] = val
            continue
        if _SENSITIVE_ENV_RE.search(key):
            continue
        out[key] = val
    return out
