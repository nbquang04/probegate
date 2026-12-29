"""Loopback URL validation and secret redaction for functional QC evaluation."""

from __future__ import annotations

import ipaddress
import os
from typing import Any
from urllib.parse import urlsplit

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def validate_target_url(url: str) -> str:
    """Validate that url is HTTP(S) pointing to loopback or an allowlisted host."""
    parsed = urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Invalid target URL scheme or host: {url!r}")
    if parsed.username or parsed.password:
        raise ValueError("Target URL must not embed credentials")

    host = parsed.hostname.lower()
    if host in _LOOPBACK_HOSTS:
        return url

    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback:
            return url
    except ValueError:
        pass

    allowlist = {
        h.strip().lower()
        for h in os.environ.get("QC_EVAL_ALLOWLIST", "").split(",")
        if h.strip()
    }
    if host in allowlist:
        return url

    raise PermissionError(f"Target host '{host}' is not loopback or in QC_EVAL_ALLOWLIST")


def redact(value: Any, secrets: list[str] | None = None) -> Any:
    """Recursively redact secret strings and sensitive header values."""
    secret_list = [s for s in (secrets or []) if isinstance(s, str) and len(s) >= 4]
    if isinstance(value, str):
        out = value
        for s in secret_list:
            out = out.replace(s, "***")
        return out
    if isinstance(value, list):
        return [redact(v, secret_list) for v in value]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            kl = str(k).lower()
            if kl in {"authorization", "api_key", "x-api-key", "token", "secret"}:
                cleaned[k] = "***"
            else:
                cleaned[k] = redact(v, secret_list)
        return cleaned
    return value
